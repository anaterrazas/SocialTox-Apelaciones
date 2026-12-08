"""Etapa 2E: cliente real de Anthropic, probado SIEMPRE con un SDK simulado.

Ninguna prueba contacta con Internet ni con Anthropic: el SDK se reemplaza por
``SDKFalso`` y ``tests/__init__.py`` bloquea los sockets no locales (los
intentos se registran y ``test_zzz_sin_red`` exige que no haya ninguno).
"""

import logging
import os
import subprocess
import sys
import threading
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import anthropic
import httpx2

from api.agente.cliente_llm import (
    ENTRADA_EXCEDE_LIMITE,
    LIMITE_LLAMADAS_REALES,
    PRECIOS_NO_VERIFICADOS,
    PRESUPUESTO_AGOTADO,
    PROVEEDOR_AUTENTICACION,
    PROVEEDOR_CONEXION,
    PROVEEDOR_ERROR,
    PROVEEDOR_LIMITE,
    PROVEEDOR_RESPUESTA_INVALIDA,
    PROVEEDOR_TIMEOUT,
    TRIAJE_REAL_DESHABILITADO,
    BloqueTexto,
    BloqueUsoHerramienta,
    ClienteLLM,
    ClienteLLMSimulado,
    ErrorProveedor,
)
from api.cliente_anthropic import (
    ESFUERZOS_COMPATIBLES,
    PRECIOS_VERIFICADOS,
    estimar_tokens_entrada,
    ClienteAnthropic,
    ControlProveedor,
    ParametrosCliente,
    estimar_costo,
)
from api.config import ConfiguracionError, cargar_config_anthropic
from api.proveedor_llm import construir_cliente_desde_entorno

RAIZ = Path(__file__).resolve().parent.parent
CLAVE_FICTICIA = "sk-ant-api03-FICTICIA-NO-ES-UNA-CLAVE-" + "x" * 20
PETICION = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


# ----------------------------------------------------------------------
# Dobles
# ----------------------------------------------------------------------
class SDKFalso:
    """Imita ``anthropic.Anthropic().messages.create``. Sin red."""

    def __init__(self, guion=()):
        self.guion = list(guion)
        self.llamadas = []
        self.messages = self
        self._lock = threading.Lock()

    def create(self, **kw):
        with self._lock:
            self.llamadas.append(kw)
            indice = len(self.llamadas) - 1
        if indice >= len(self.guion):
            raise AssertionError("el SDK falso no tiene más respuestas")
        paso = self.guion[indice]
        if isinstance(paso, BaseException):
            raise paso
        return paso


def uso(entrada=100, salida=20, **extra):
    return SimpleNamespace(input_tokens=entrada, output_tokens=salida, **extra)


def msg_texto(texto="{}", *, entrada=100, salida=20, stop="end_turn", usage="auto"):
    return SimpleNamespace(
        stop_reason=stop,
        content=[SimpleNamespace(type="text", text=texto)],
        usage=uso(entrada, salida) if usage == "auto" else usage,
    )


def msg_herramientas(*nombres, entrada=100, salida=20):
    return SimpleNamespace(
        stop_reason="tool_use",
        content=[
            SimpleNamespace(type="tool_use", id=f"toolu_{n}", name=nombre, input={})
            for n, nombre in enumerate(nombres, start=1)
        ],
        usage=uso(entrada, salida),
    )


def error_estado(clase, estado):
    return clase("x", response=httpx2.Response(estado, request=PETICION), body=None)


def parametros(**kw):
    base = dict(modelo="claude-haiku-5-5", max_tokens_salida=500,
                max_tokens_entrada=20000, timeout_segundos=12.5)
    base.update(kw)
    return ParametrosCliente(**base)


def cliente(sdk, *, control=None, params=None, **kw_control):
    kw_control.setdefault("triaje_habilitado", True)
    kw_control.setdefault("max_analisis", 50)
    kw_control.setdefault("max_solicitudes", 100)
    control = control or ControlProveedor(**kw_control)
    return ClienteAnthropic(sdk=sdk, parametros=params or parametros(), control=control)


def llamar(cli, *, herramientas=True, texto="hola", max_tokens=300):
    return cli.crear_mensaje(
        sistema="sistema",
        mensajes=[{"role": "user", "content": texto}],
        herramientas=[{"name": "obtener_apelacion"}] if herramientas else [],
        max_tokens=max_tokens,
    )


def entorno(extra=None):
    """Entorno del proceso sin ninguna variable de Anthropic/SocialTOX-Anthropic
    (para no depender de un .env local), conservando las del sistema (Windows
    necesita SYSTEMROOT para inicializar SSL)."""
    base = {k: v for k, v in os.environ.items()
            if not k.startswith(("ANTHROPIC_", "SOCIALTOX_ANTHROPIC_"))}
    base.update(extra or {})
    return patch.dict(os.environ, base, clear=True)


ENTORNO_VALIDO = {
    "SOCIALTOX_ANTHROPIC_ENABLED": "true",
    "ANTHROPIC_API_KEY": CLAVE_FICTICIA,
}


# ======================================================================
class TestConfiguracionYActivacion(unittest.TestCase):
    def construir(self, env, fabrica=None):
        fabrica = fabrica or Mock(return_value=SDKFalso())
        with entorno(env):
            return construir_cliente_desde_entorno(fabrica), fabrica

    def test_1_el_cliente_simulado_sigue_funcionando(self):
        sim = ClienteLLMSimulado([msg_texto])
        self.assertIs(sim.para_solicitud(), sim)
        self.assertIsInstance(sim, ClienteLLM)
        from api.agente.cliente_llm import respuesta_final

        sim = ClienteLLMSimulado([respuesta_final({"accion": "ANALIZAR"})])
        r = sim.crear_mensaje(sistema="s", mensajes=[], herramientas=[], max_tokens=5)
        self.assertEqual(r.motivo_parada, "end_turn")

    def test_2_el_cliente_real_se_construye_sin_llamar(self):
        # Con el SDK REAL (solo construcción; el bloqueo de sockets lo vigila).
        from tests import INTENTOS_DE_RED_BLOQUEADOS

        antes = len(INTENTOS_DE_RED_BLOQUEADOS)
        with entorno(ENTORNO_VALIDO):
            cli = construir_cliente_desde_entorno()
        self.assertIsInstance(cli, ClienteAnthropic)
        self.assertEqual(cli.modelo, "claude-haiku-5-5")
        self.assertEqual(len(INTENTOS_DE_RED_BLOQUEADOS), antes)

    def test_sdk_real_se_crea_sin_reintentos(self):
        from api.proveedor_llm import _crear_sdk

        sdk = _crear_sdk(CLAVE_FICTICIA, 7.0)
        self.assertEqual(sdk.max_retries, 0)

    def test_3_desactivado_por_defecto_aunque_exista_la_clave(self):
        for env in ({"ANTHROPIC_API_KEY": CLAVE_FICTICIA},
                    {**ENTORNO_VALIDO, "SOCIALTOX_ANTHROPIC_ENABLED": "false"},
                    {**ENTORNO_VALIDO, "SOCIALTOX_ANTHROPIC_ENABLED": "1"},
                    {**ENTORNO_VALIDO, "SOCIALTOX_ANTHROPIC_ENABLED": "yes"},
                    {**ENTORNO_VALIDO, "SOCIALTOX_ANTHROPIC_ENABLED": ""}):
            cli, fabrica = self.construir(env)
            self.assertIsNone(cli, env)
            fabrica.assert_not_called()

    def test_4_sin_clave_o_con_clave_de_ejemplo_no_se_activa(self):
        for clave in (None, "", "   ", "corta", "tu-llave-de-anthropic-aqui", "cambia-este-" + "x" * 30):
            env = {"SOCIALTOX_ANTHROPIC_ENABLED": "true"}
            if clave is not None:
                env["ANTHROPIC_API_KEY"] = clave
            cli, fabrica = self.construir(env)
            self.assertIsNone(cli, clave)
            fabrica.assert_not_called()

    def test_5_configuracion_incorrecta_se_detecta_antes_de_llamar(self):
        malas = [
            {"SOCIALTOX_ANTHROPIC_MODEL": "Modelo Raro!"},
            {"SOCIALTOX_ANTHROPIC_MODEL": "claude-modelo-sin-precios"},
            {"SOCIALTOX_ANTHROPIC_MAX_OUTPUT_TOKENS": "0"},
            {"SOCIALTOX_ANTHROPIC_MAX_OUTPUT_TOKENS": "abc"},
            {"SOCIALTOX_ANTHROPIC_MAX_INPUT_TOKENS": "999999"},
            {"SOCIALTOX_ANTHROPIC_TIMEOUT_SECONDS": "0"},
            {"SOCIALTOX_ANTHROPIC_TIMEOUT_SECONDS": "x"},
            {"SOCIALTOX_ANTHROPIC_MAX_REAL_ANALYSES": "0"},
            {"SOCIALTOX_ANTHROPIC_MAX_REQUESTS": "-3"},
            {"SOCIALTOX_ANTHROPIC_BUDGET_USD": "0"},
            {"SOCIALTOX_ANTHROPIC_BUDGET_USD": "NaN"},
            {"SOCIALTOX_ANTHROPIC_BUDGET_USD": "cinco"},
            {"SOCIALTOX_ANTHROPIC_TRIAGE_ENABLED": "quizas"},
        ]
        for extra in malas:
            cli, fabrica = self.construir({**ENTORNO_VALIDO, **extra})
            self.assertIsNone(cli, extra)
            fabrica.assert_not_called()

    def test_valores_por_defecto_y_personalizados(self):
        with entorno():
            c = cargar_config_anthropic()
        self.assertEqual(
            (c.modelo, c.max_tokens_salida, c.max_tokens_entrada, c.timeout_segundos,
             c.max_analisis_reales, c.max_solicitudes, c.presupuesto_usd, c.triaje_habilitado),
            # 10 análisis reales (= cupo diario de AnalisisStore) y 60 solicitudes
            # (10 análisis x 6 iteraciones como máximo).
            ("claude-haiku-5-5", 1024, 40000, 30.0, 10, 60, Decimal("5"), False),
        )
        env = {"SOCIALTOX_ANTHROPIC_MODEL": "claude-otro-x", "SOCIALTOX_ANTHROPIC_MAX_OUTPUT_TOKENS": "256",
               "SOCIALTOX_ANTHROPIC_BUDGET_USD": "2.5", "SOCIALTOX_ANTHROPIC_TRIAGE_ENABLED": "TRUE"}
        with entorno(env):
            c = cargar_config_anthropic()
        self.assertEqual((c.modelo, c.max_tokens_salida, c.presupuesto_usd, c.triaje_habilitado),
                         ("claude-otro-x", 256, Decimal("2.5"), True))
        with entorno({"SOCIALTOX_ANTHROPIC_TIMEOUT_SECONDS": "x"}):
            with self.assertRaises(ConfiguracionError):
                cargar_config_anthropic()

    def test_configuracion_valida_construye_con_los_limites_pedidos(self):
        env = {**ENTORNO_VALIDO, "SOCIALTOX_ANTHROPIC_MAX_OUTPUT_TOKENS": "200",
               "SOCIALTOX_ANTHROPIC_TIMEOUT_SECONDS": "9"}
        sdk = SDKFalso([msg_texto()])
        fabrica = Mock(return_value=sdk)
        cli, _ = self.construir(env, fabrica)
        fabrica.assert_called_once_with(CLAVE_FICTICIA, 9.0)
        self.assertEqual(sdk.llamadas, [])  # construir no llama
        self.assertFalse(cli.control.instantanea()["limites"]["triaje_real_habilitado"])

    def test_importar_los_modulos_no_importa_el_sdk_ni_llama(self):
        codigo = (
            f"import sys; sys.path.insert(0, {str(RAIZ)!r});"
            "import api.cliente_anthropic, api.proveedor_llm, api.config;"
            "print('anthropic' in sys.modules)"
        )
        salida = subprocess.run(
            [sys.executable, "-I", "-c", codigo], cwd=RAIZ, capture_output=True, text=True, timeout=60,
            env={**os.environ, "SOCIALTOX_ANTHROPIC_ENABLED": "false"},
        )
        self.assertEqual(salida.returncode, 0, salida.stderr)
        self.assertEqual(salida.stdout.strip(), "False")


# ======================================================================
class TestClienteAnthropic(unittest.TestCase):
    def test_6_se_respeta_el_maximo_de_tokens_y_los_parametros(self):
        sdk = SDKFalso([msg_texto(), msg_texto()])
        cli = cliente(sdk, params=parametros(max_tokens_salida=500))
        llamar(cli, max_tokens=300)
        llamar(cli, max_tokens=4000)  # el agente pide más que el tope configurado
        self.assertEqual([c["max_tokens"] for c in sdk.llamadas], [300, 500])
        k = sdk.llamadas[0]
        self.assertEqual(k["model"], "claude-haiku-5-5")
        self.assertEqual(k["thinking"], {"type": "disabled"})
        self.assertEqual(k["output_config"], {"effort": "medium"})
        self.assertNotIn("temperature", k)
        self.assertEqual(k["tools"], [{"name": "obtener_apelacion"}])

    def test_triaje_no_envia_herramientas(self):
        sdk = SDKFalso([msg_texto()])
        llamar(cliente(sdk), herramientas=False)
        self.assertNotIn("tools", sdk.llamadas[0])

    def test_7_se_respeta_el_timeout(self):
        sdk = SDKFalso([msg_texto(), error_estado_timeout()])
        cli = cliente(sdk, params=parametros(timeout_segundos=12.5))
        llamar(cli)
        self.assertEqual(sdk.llamadas[0]["timeout"], 12.5)
        with self.assertRaises(ErrorProveedor) as c:
            llamar(cli)
        self.assertEqual(c.exception.codigo, PROVEEDOR_TIMEOUT)

    def test_8_error_de_autenticacion(self):
        for exc in (error_estado(anthropic.AuthenticationError, 401),
                    error_estado(anthropic.PermissionDeniedError, 403)):
            sdk = SDKFalso([exc])
            with self.assertRaises(ErrorProveedor) as c:
                llamar(cliente(sdk))
            self.assertEqual(c.exception.codigo, PROVEEDOR_AUTENTICACION)

    def test_9_limite_del_proveedor_sin_reintentos(self):
        sdk = SDKFalso([error_estado(anthropic.RateLimitError, 429), msg_texto()])
        with self.assertRaises(ErrorProveedor) as c:
            llamar(cliente(sdk))
        self.assertEqual(c.exception.codigo, PROVEEDOR_LIMITE)
        self.assertEqual(len(sdk.llamadas), 1)  # nunca reintenta

    def test_10_error_de_conexion_y_otros_errores_http(self):
        sdk = SDKFalso([anthropic.APIConnectionError(request=PETICION),
                        error_estado(anthropic.InternalServerError, 500),
                        RuntimeError("detalle-secreto")])
        codigos = []
        cli = cliente(sdk)
        for _ in range(3):
            with self.assertRaises(ErrorProveedor) as c:
                llamar(cli)
            codigos.append(c.exception.codigo)
            self.assertNotIn("secreto", str(c.exception))
        self.assertEqual(codigos, [PROVEEDOR_CONEXION, PROVEEDOR_ERROR, PROVEEDOR_ERROR])

    def test_11_respuestas_invalidas(self):
        malas = [
            msg_texto(stop="max_tokens"),
            msg_texto(stop="refusal"),
            SimpleNamespace(stop_reason="end_turn", content=[], usage=uso()),
            SimpleNamespace(stop_reason="end_turn", content="texto", usage=uso()),
            SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="server_tool_use")], usage=uso()),
            SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=5)], usage=uso()),
            SimpleNamespace(stop_reason="tool_use", usage=uso(), content=[
                SimpleNamespace(type="tool_use", id="t1", name="x", input="no-es-objeto")]),
            None,
        ]
        for mala in malas:
            sdk = SDKFalso([mala])
            with self.assertRaises(ErrorProveedor) as c:
                llamar(cliente(sdk))
            self.assertEqual(c.exception.codigo, PROVEEDOR_RESPUESTA_INVALIDA, mala)

    def test_conversion_de_bloques_y_razonamiento_descartado(self):
        resp = SimpleNamespace(
            stop_reason="tool_use", usage=uso(),
            content=[SimpleNamespace(type="thinking", thinking="RAZONAMIENTO-PRIVADO"),
                     SimpleNamespace(type="text", text="hola"),
                     SimpleNamespace(type="tool_use", id="toolu_1", name="obtener_apelacion", input={})],
        )
        r = llamar(cliente(SDKFalso([resp])))
        self.assertEqual(r.motivo_parada, "tool_use")
        self.assertEqual(r.contenido, (BloqueTexto("hola"),
                                       BloqueUsoHerramienta("toolu_1", "obtener_apelacion", {})))
        self.assertNotIn("PRIVADO", repr(r))

    def test_12_se_registran_tokens_y_duracion(self):
        sdk = SDKFalso([msg_texto(entrada=120, salida=30), msg_texto(entrada=80, salida=10)])
        tiempos = iter([0.0, 0.5, 1.0, 3.0])
        cli = ClienteAnthropic(sdk=sdk, parametros=parametros(), control=ControlProveedor(triaje_habilitado=True, max_analisis=5),
                               reloj=lambda: next(tiempos))
        llamar(cli)
        llamar(cli)
        i = cli.control.instantanea()
        self.assertEqual((i["tokens_entrada"], i["tokens_salida"]), (200, 40))
        self.assertEqual(i["solicitudes_con_uso_reportado"], 2)
        self.assertEqual(i["duracion_total_segundos"], 2.5)
        self.assertEqual(Decimal(i["costo_estimado_usd"]), Decimal("0.000040"))  # (120+80)*0.10 + (30+10)*0.50, por millón

    def test_sin_datos_de_uso_no_se_inventa_consumo(self):
        sdk = SDKFalso([msg_texto(usage=SimpleNamespace(input_tokens=None, output_tokens=None))])
        cli = cliente(sdk)
        llamar(cli)
        i = cli.control.instantanea()
        self.assertEqual((i["tokens_entrada"], i["tokens_salida"]), (0, 0))
        self.assertEqual((i["solicitudes_con_uso_reportado"], i["solicitudes_sin_uso_reportado"]), (0, 1))
        self.assertGreater(Decimal(i["costo_estimado_usd"]), 0)  # peor caso conservador

    def test_13_el_costo_usa_solo_precios_verificados(self):
        p = PRECIOS_VERIFICADOS["claude-haiku-5-5"]
        self.assertEqual(p.entrada_usd_por_mtok, Decimal("0.10"))
        self.assertEqual(p.salida_usd_por_mtok, Decimal("0.50"))
        self.assertIn("platform.claude.com", p.fuente)
        self.assertEqual(estimar_costo("claude-haiku-5-5", 1000, 500), Decimal("0.00035"))
        # Prompt largo (> 100 000 tokens): tarifas largas oficiales.
        self.assertEqual(estimar_costo("claude-haiku-5-5", 200_000, 1000),
                         (Decimal(200_000) * Decimal("0.50") + Decimal(1000) * Decimal("2.50")) / 1_000_000)
        for caso in (("claude-desconocido", 1, 1), ("claude-haiku-5-5", None, 1), ("claude-haiku-5-5", 1, None)):
            self.assertIsNone(estimar_costo(*caso))
        # Un modelo sin precios verificados no puede llamar: no hay tope posible.
        sdk = SDKFalso([msg_texto()])
        cli = cliente(sdk, params=parametros(modelo="claude-desconocido"))
        with self.assertRaises(ErrorProveedor) as c:
            llamar(cli)
        self.assertEqual(c.exception.codigo, PRECIOS_NO_VERIFICADOS)
        self.assertEqual(sdk.llamadas, [])

    def test_tokens_de_cache_dejan_el_costo_sin_estimar(self):
        r = msg_texto(usage=uso(100, 20, cache_read_input_tokens=50, cache_creation_input_tokens=0))
        cli = cliente(SDKFalso([r]))
        llamar(cli)
        self.assertEqual(cli.control.instantanea()["solicitudes_sin_uso_reportado"], 1)

    def test_entrada_demasiado_grande_se_rechaza_antes_de_llamar(self):
        sdk = SDKFalso([msg_texto()])
        cli = cliente(sdk, params=parametros(max_tokens_entrada=1000))
        with self.assertRaises(ErrorProveedor) as c:
            llamar(cli, texto="x" * 5000)
        self.assertEqual(c.exception.codigo, ENTRADA_EXCEDE_LIMITE)
        self.assertEqual(sdk.llamadas, [])
        self.assertEqual(cli.control.instantanea()["solicitudes_autorizadas"], 0)

    def test_triaje_real_esta_deshabilitado_por_defecto(self):
        sdk = SDKFalso([msg_texto()])
        cli = ClienteAnthropic(sdk=sdk, parametros=parametros(), control=ControlProveedor())
        with self.assertRaises(ErrorProveedor) as c:
            llamar(cli, herramientas=False)
        self.assertEqual(c.exception.codigo, TRIAJE_REAL_DESHABILITADO)
        self.assertEqual(sdk.llamadas, [])

    def test_ni_la_clave_ni_el_contenido_aparecen_en_errores_ni_logs(self):
        sdk = SDKFalso([error_estado(anthropic.AuthenticationError, 401)])
        cli = cliente(sdk)
        with self.assertLogs("api.cliente_anthropic", level=logging.DEBUG) as logs:
            with self.assertRaises(ErrorProveedor) as c:
                llamar(cli, texto="COMENTARIO-PRIVADO-DEL-USUARIO")
        todo = str(c.exception) + "\n".join(logs.output)
        for prohibido in (CLAVE_FICTICIA, "sk-ant", "COMENTARIO-PRIVADO"):
            self.assertNotIn(prohibido, todo)

    def test_validaciones_de_construccion(self):
        with self.assertRaises(TypeError):
            ClienteAnthropic(sdk=object(), parametros=parametros(), control=ControlProveedor())
        with self.assertRaises(ValueError):
            ControlProveedor(max_analisis=0)
        with self.assertRaises(ValueError):
            ControlProveedor(presupuesto_usd=Decimal("-1"))


# ======================================================================
class TestEstimacionYReserva(unittest.TestCase):
    ESPANOL = "Señor moderador: ¿cómo está? Me bloquearon injustamente; fue una broma. " * 20
    EMOJIS = "😀🔥👍🏽🇲🇽👩‍👩‍👧‍👦 " * 40
    ESPECIALES = "ñÑáéíóúüÜ¿¡€£¥©®™±≤≥∞∑π日本語中文한국어العربيةעברית\u0000\n\t\"\\ " * 20

    def mensaje(self, texto):
        return [{"role": "user", "content": texto}]

    def test_1_el_texto_espanol_se_estima_por_exceso(self):
        n_bytes = len(self.ESPANOL.encode("utf-8"))
        est = estimar_tokens_entrada("sistema", self.mensaje(self.ESPANOL), [])
        # Cota superior: nunca menos tokens que bytes (un token cubre >= 1 byte),
        # más sobrecarga fija y margen. El español real ronda 1 token por 3-4 caracteres.
        self.assertGreaterEqual(est, n_bytes)
        self.assertGreater(est, len(self.ESPANOL) // 3)  # más conservador que chars/3

    def test_2_emojis_y_caracteres_especiales_no_se_subestiman(self):
        for texto in (self.EMOJIS, self.ESPECIALES):
            n_bytes = len(texto.encode("utf-8"))
            est = estimar_tokens_entrada("s", self.mensaje(texto), [])
            self.assertGreaterEqual(est, n_bytes, texto[:10])
            # La estimación antigua (caracteres / 3) quedaba por debajo de los bytes:
            self.assertLess(len(texto) // 3 + 1, n_bytes)
        # Un emoji de 4 bytes cuenta 4, no 1/3.
        self.assertGreater(
            estimar_tokens_entrada("", self.mensaje("😀" * 100), []),
            estimar_tokens_entrada("", self.mensaje("a" * 100), []) + 200,
        )

    def test_la_estimacion_incluye_herramientas_y_sistema(self):
        base = estimar_tokens_entrada("", self.mensaje("hola"), [])
        self.assertGreater(estimar_tokens_entrada("x" * 1000, self.mensaje("hola"), []), base + 999)
        self.assertGreater(estimar_tokens_entrada("", self.mensaje("hola"), [{"name": "n" * 500}]), base + 499)

    def test_3_se_rechazan_entradas_que_exceden_el_limite_antes_de_llamar(self):
        for texto in (self.ESPANOL * 4, self.EMOJIS * 6, self.ESPECIALES * 3, "x" * 50_000):
            sdk = SDKFalso([msg_texto()])
            cli = cliente(sdk, params=parametros(max_tokens_entrada=3000))
            est = estimar_tokens_entrada("sistema", [{"role": "user", "content": texto}], [])
            self.assertGreater(est, 3000)
            with self.assertRaises(ErrorProveedor) as c:
                llamar(cli, texto=texto)
            self.assertEqual(c.exception.codigo, ENTRADA_EXCEDE_LIMITE)
            self.assertEqual(sdk.llamadas, [])
            self.assertEqual(cli.control.instantanea()["solicitudes_autorizadas"], 0)

    def test_una_entrada_dentro_del_limite_se_acepta(self):
        sdk = SDKFalso([msg_texto()])
        cli = cliente(sdk, params=parametros(max_tokens_entrada=3000))
        llamar(cli, texto="x" * 500)
        self.assertEqual(len(sdk.llamadas), 1)

    def test_4_la_reserva_contempla_el_maximo_de_entrada_y_de_salida(self):
        # La reserva NO depende del tamaño de esta solicitud: usa los máximos.
        # 2000 * 0.10/M + 400 * 0.50/M = 0.0004 USD.
        sdk = SDKFalso([msg_texto(entrada=10, salida=1)])
        ctl = ControlProveedor(triaje_habilitado=True, max_analisis=5, max_solicitudes=5,
                               presupuesto_usd=Decimal("0.00039"))
        cli = ClienteAnthropic(sdk=sdk, parametros=parametros(max_tokens_entrada=2000, max_tokens_salida=400),
                               control=ctl)
        with self.assertRaises(ErrorProveedor) as c:
            llamar(cli, texto="hola", max_tokens=400)  # solicitud diminuta, reserva 0.0004 > 0.00039
        self.assertEqual(c.exception.codigo, PRESUPUESTO_AGOTADO)
        self.assertEqual(sdk.llamadas, [])
        # Con presupuesto justo para la reserva sí pasa, y se libera al liquidar.
        ctl2 = ControlProveedor(triaje_habilitado=True, max_analisis=5, max_solicitudes=5,
                                presupuesto_usd=Decimal("0.0004"))
        cli2 = ClienteAnthropic(sdk=SDKFalso([msg_texto(entrada=10, salida=1)]),
                                parametros=parametros(max_tokens_entrada=2000, max_tokens_salida=400), control=ctl2)
        llamar(cli2, texto="hola", max_tokens=400)
        i = ctl2.instantanea()
        self.assertEqual(Decimal(i["costo_en_vuelo_peor_caso_usd"]), 0)
        self.assertEqual(Decimal(i["costo_estimado_usd"]), Decimal("0.0000015"))

    def test_la_reserva_en_vuelo_mas_lo_acumulado_bloquea_nuevas_llamadas(self):
        entra, sigue = threading.Event(), threading.Event()

        class SDKBloqueado(SDKFalso):
            def create(self, **kw):
                entra.set()
                sigue.wait(timeout=10)
                return super().create(**kw)

        sdk = SDKBloqueado([msg_texto(entrada=10, salida=1)])
        # Reserva por solicitud 0.0004; el presupuesto (0.0005) solo admite una en vuelo.
        ctl = ControlProveedor(triaje_habilitado=True, max_analisis=5, max_solicitudes=5,
                               presupuesto_usd=Decimal("0.0005"))
        cli = ClienteAnthropic(sdk=sdk, parametros=parametros(max_tokens_entrada=2000, max_tokens_salida=400),
                               control=ctl)
        hilo = threading.Thread(target=lambda: llamar(cli, max_tokens=400))
        hilo.start()
        self.assertTrue(entra.wait(timeout=10))
        with self.assertRaises(ErrorProveedor) as c:  # la primera sigue en vuelo
            llamar(cli, max_tokens=400)
        self.assertEqual(c.exception.codigo, PRESUPUESTO_AGOTADO)
        sigue.set()
        hilo.join(timeout=10)
        self.assertEqual(len(sdk.llamadas), 1)

    def test_5_sin_contactar_al_proveedor_cuando_se_supera_el_presupuesto(self):
        sdk = SDKFalso([msg_texto()])
        cli = cliente(sdk, presupuesto_usd=Decimal("0.0001"))  # reserva por defecto > 0.0001
        with self.assertRaises(ErrorProveedor) as c:
            llamar(cli)
        self.assertEqual(c.exception.codigo, PRESUPUESTO_AGOTADO)
        self.assertTrue(c.exception.rechazo_previo)
        self.assertEqual(sdk.llamadas, [])

    def test_una_subestimacion_real_queda_registrada(self):
        # La API reporta más tokens de entrada que la estimación local.
        sdk = SDKFalso([msg_texto(entrada=500_000, salida=1)])
        cli = cliente(sdk)
        llamar(cli)
        self.assertEqual(cli.control.instantanea()["subestimaciones_de_entrada"], 1)

    def test_8_thinking_desactivado_con_esfuerzo_compatible(self):
        self.assertEqual(ESFUERZOS_COMPATIBLES, ("low", "medium", "high"))
        for esfuerzo in ESFUERZOS_COMPATIBLES:
            sdk = SDKFalso([msg_texto()])
            llamar(cliente(sdk, params=parametros(esfuerzo=esfuerzo)))
            k = sdk.llamadas[0]
            self.assertEqual(k["thinking"], {"type": "disabled"})
            self.assertEqual(k["output_config"], {"effort": esfuerzo})
            self.assertEqual(set(k), {"model", "max_tokens", "system", "messages", "thinking",
                                      "output_config", "timeout", "tools"})
            for prohibido in ("temperature", "top_p", "top_k", "budget_tokens"):
                self.assertNotIn(prohibido, k)
        for malo in ("xhigh", "max", "", "HIGH", None):
            with self.assertRaises(ValueError, msg=str(malo)):
                parametros(esfuerzo=malo)

    def test_el_esfuerzo_se_configura_y_se_valida_por_entorno(self):
        with entorno({"SOCIALTOX_ANTHROPIC_EFFORT": "LOW"}):
            self.assertEqual(cargar_config_anthropic().esfuerzo, "low")
        with entorno():
            self.assertEqual(cargar_config_anthropic().esfuerzo, "medium")
        for malo in ("xhigh", "max", "alto"):
            with entorno({"SOCIALTOX_ANTHROPIC_EFFORT": malo}):
                with self.assertRaises(ConfiguracionError):
                    cargar_config_anthropic()
            with entorno({**ENTORNO_VALIDO, "SOCIALTOX_ANTHROPIC_EFFORT": malo}):
                self.assertIsNone(construir_cliente_desde_entorno(Mock()))

    def test_9_los_bloques_de_razonamiento_se_siguen_descartando(self):
        resp = SimpleNamespace(
            stop_reason="end_turn", usage=uso(),
            content=[SimpleNamespace(type="thinking", thinking="RAZONAMIENTO-PRIVADO"),
                     SimpleNamespace(type="redacted_thinking", data="OPACO"),
                     SimpleNamespace(type="text", text="{}")],
        )
        r = llamar(cliente(SDKFalso([resp])))
        self.assertEqual(r.contenido, (BloqueTexto("{}"),))
        solo = SimpleNamespace(stop_reason="end_turn", usage=uso(),
                               content=[SimpleNamespace(type="thinking", thinking="x")])
        with self.assertRaises(ErrorProveedor):  # solo razonamiento: respuesta inválida
            llamar(cliente(SDKFalso([solo])))

    def test_10_el_cliente_simulado_sigue_funcionando(self):
        from api.agente.cliente_llm import respuesta_final

        sim = ClienteLLMSimulado([respuesta_final({"accion": "ANALIZAR"})])
        self.assertIs(sim.para_solicitud(), sim)
        r = sim.crear_mensaje(sistema="s", mensajes=[], herramientas=[], max_tokens=5)
        self.assertEqual(r.contenido[0].texto, '{"accion": "ANALIZAR"}')


def error_estado_timeout():
    return anthropic.APITimeoutError(request=PETICION)


# ======================================================================
class TestLimitesDeLlamadasReales(unittest.TestCase):
    def test_14_un_solo_analisis_real_por_proceso(self):
        sdk = SDKFalso([msg_herramientas("obtener_apelacion"), msg_texto(), msg_texto()])
        cli = cliente(sdk, max_analisis=1)
        v1 = cli.para_solicitud()
        llamar(v1)
        llamar(v1)  # segunda iteración del MISMO análisis: permitida
        self.assertEqual(cli.control.instantanea()["analisis_reales"], 1)
        with self.assertRaises(ErrorProveedor) as c:
            llamar(cli.para_solicitud())  # otro análisis: rechazado
        self.assertEqual(c.exception.codigo, LIMITE_LLAMADAS_REALES)
        self.assertEqual(len(sdk.llamadas), 2)  # el rechazado no contactó al SDK

    def test_el_triaje_no_cuenta_como_analisis_nuevo(self):
        sdk = SDKFalso([msg_texto(), msg_texto()])
        cli = cliente(sdk, max_analisis=1)
        v = cli.para_solicitud()
        llamar(v, herramientas=False)
        llamar(v, herramientas=True)
        self.assertEqual(cli.control.instantanea()["analisis_reales"], 1)

    def test_15_el_limite_es_atomico_ante_concurrencia(self):
        hilos_n = 40
        sdk = SDKFalso([msg_texto()] * hilos_n)
        cli = cliente(sdk, max_analisis=1, max_solicitudes=100)
        barrera = threading.Barrier(hilos_n)
        resultados = []

        def trabajo():
            vista = cli.para_solicitud()
            barrera.wait(timeout=10)
            try:
                llamar(vista)
                resultados.append("ok")
            except ErrorProveedor as e:
                resultados.append(e.codigo)

        hilos = [threading.Thread(target=trabajo) for _ in range(hilos_n)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(timeout=20)
        self.assertEqual(resultados.count("ok"), 1)
        self.assertEqual(resultados.count(LIMITE_LLAMADAS_REALES), hilos_n - 1)
        self.assertEqual(len(sdk.llamadas), 1)

    def test_el_tope_de_solicitudes_tambien_se_respeta(self):
        sdk = SDKFalso([msg_texto()] * 5)
        cli = cliente(sdk, max_analisis=5, max_solicitudes=2)
        v = cli.para_solicitud()
        llamar(v)
        llamar(v)
        with self.assertRaises(ErrorProveedor) as c:
            llamar(v)
        self.assertEqual(c.exception.codigo, LIMITE_LLAMADAS_REALES)
        self.assertEqual(len(sdk.llamadas), 2)

    def test_16_el_presupuesto_impide_nuevas_llamadas(self):
        # Reserva (peor caso) = 2000 tokens de entrada máx. * 0.10/Mtok + 300 de salida
        # * 0.50/Mtok = 0.00035 USD; el gasto real de la primera es 0.00026.
        sdk = SDKFalso([msg_texto(entrada=100, salida=500)] * 5)
        cli = cliente(sdk, max_analisis=10, max_solicitudes=50, presupuesto_usd=Decimal("0.0004"),
                      params=parametros(max_tokens_entrada=2000, max_tokens_salida=500))
        v = cli.para_solicitud()
        llamar(v)  # gasto real ≈ 0.00026
        with self.assertRaises(ErrorProveedor) as c:
            llamar(v)
        self.assertEqual(c.exception.codigo, PRESUPUESTO_AGOTADO)
        self.assertEqual(len(sdk.llamadas), 1)

    def test_presupuesto_demasiado_pequeno_rechaza_la_primera_llamada(self):
        sdk = SDKFalso([msg_texto()])
        cli = cliente(sdk, presupuesto_usd=Decimal("0.0000001"))
        with self.assertRaises(ErrorProveedor) as c:
            llamar(cli)
        self.assertEqual(c.exception.codigo, PRESUPUESTO_AGOTADO)
        self.assertEqual(sdk.llamadas, [])

    def test_el_presupuesto_es_atomico_ante_concurrencia(self):
        n = 30
        sdk = SDKFalso([msg_texto(entrada=100, salida=500)] * n)
        # Cabe una sola solicitud en vuelo (reserva 0.00035; presupuesto 0.0004).
        cli = cliente(sdk, max_analisis=100, max_solicitudes=100, presupuesto_usd=Decimal("0.0004"),
                      params=parametros(max_tokens_entrada=2000, max_tokens_salida=500))
        barrera = threading.Barrier(n)
        resultados = []

        def trabajo():
            vista = cli.para_solicitud()
            barrera.wait(timeout=10)
            try:
                llamar(vista)
                resultados.append("ok")
            except ErrorProveedor as e:
                resultados.append(e.codigo)

        hilos = [threading.Thread(target=trabajo) for _ in range(n)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(timeout=20)
        self.assertEqual(resultados.count("ok"), 1)
        self.assertEqual(resultados.count(PRESUPUESTO_AGOTADO), n - 1)

    def test_los_errores_que_pudieron_facturarse_siguen_contando_en_el_presupuesto(self):
        sdk = SDKFalso([error_estado_timeout(), error_estado(anthropic.AuthenticationError, 401)])
        cli = cliente(sdk, max_analisis=10)
        for _ in range(2):
            with self.assertRaises(ErrorProveedor):
                llamar(cli)
        i = cli.control.instantanea()
        self.assertGreater(Decimal(i["costo_estimado_usd"]), 0)  # solo el timeout
        self.assertEqual(Decimal(i["costo_en_vuelo_peor_caso_usd"]), 0)
        self.assertEqual(i["errores_por_codigo"], {PROVEEDOR_TIMEOUT: 1, PROVEEDOR_AUTENTICACION: 1})


if __name__ == "__main__":
    unittest.main()
