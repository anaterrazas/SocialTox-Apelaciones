"""Corrección final: (A) herramientas sin argumentos, (B) límites del proveedor
real por proceso y (C) restricción actual frente a la sanción apelada.

Todo con clientes SIMULADOS (ClienteLLMSimulado o un SDK falso): ninguna
prueba contacta con Anthropic ni con otro proveedor.
"""

import json
import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from api.agente.agente_apelaciones import AgenteApelaciones, CODIGO_USO_INDEBIDO
from api.agente.cliente_llm import respuesta_con_herramientas, respuesta_final
from api.agente.fuente_apelacion import crear_registro_apelacion
from api.agente.herramientas import (
    ERROR_ARGUMENTOS_INVALIDOS,
    ERROR_ARGUMENTOS_NO_ADMITIDOS,
    Herramienta,
    RegistroHerramientas,
)
from api.analisis_store import COMPLETADO, FALLIDO, AnalisisStore
from api.apelaciones_store import APROBADA, ApelacionesStore
from api.auditoria_apelaciones import RegistroAuditoria
from api.config import (
    MAX_ANALISIS_REALES_DEFECTO,
    MAX_SOLICITUDES_DEFECTO,
    cargar_config_anthropic,
)
from api.incidentes_store import IncidentesStore
from api.moderation_store import ModerationStore
from api.rutas_apelaciones import obtener_registro_auditoria

import tests.test_proveedor_http as _prov
from tests.test_agente_apelaciones import (
    LOGGER_AGENTE,
    MINIMAS,
    TODAS,
    Base as BaseAgente,
    Mundo,
    recomendacion,
)
from tests.test_agente_integracion_api import AUTH, BASE, CLASIFICADOR_REAL, TEXTO_OFENSIVO
from tests.test_cliente_anthropic import ENTORNO_VALIDO, SDKFalso, entorno, msg_texto, parametros

TRES = ("obtener_apelacion", "obtener_incidente", "reevaluar_comentario")
JUST = "Revisé el caso manualmente: la decisión se toma sin la recomendación del agente."


def setUpModule():
    _prov.setUpModule()  # importa api.main con el entorno de prueba


# ======================================================================
# A. Herramientas sin argumentos
# ======================================================================
class TestA_ReproduccionDelFallo(BaseAgente):
    """Reproduce el registro real: las tres herramientas reciben un objeto NO
    vacío cuyas claves no son identificadores simples, en dos turnos."""

    @staticmethod
    def _turno(prefijo="a"):
        return respuesta_con_herramientas(*[(n, {"": ""}) for n in TRES], prefijo=prefijo)

    def test_reproduce_exactamente_el_registro_observado(self):
        with self.assertLogs(LOGGER_AGENTE, level="WARNING") as capturado:
            _, _, r = self.correr([self._turno("a"), self._turno("b")])
        self.assertFallo(r, CODIGO_USO_INDEBIDO)
        log = "\n".join(capturado.output)
        self.assertIn("FALLIDO (USO_INDEBIDO_HERRAMIENTAS): 6 llamadas a herramientas, 6 con error", log)
        for turno in (1, 2):
            for nombre in TRES:
                # Mismo formato que el registro real, ahora con el número de
                # claves descartadas (antes la lista vacía lo ocultaba).
                self.assertIn(
                    f"turno={turno} herramienta={nombre} codigo=ARGUMENTOS_NO_ADMITIDOS "
                    "argumentos_rechazados=[] argumentos_descartados=1",
                    log,
                )

    def test_la_causa_es_un_objeto_no_vacio_con_claves_no_registrables(self):
        registro = RegistroHerramientas(
            [Herramienta("obtener_apelacion", "Prueba sin argumentos.", lambda: {"ok": True})]
        )
        casos = {
            "": 1, "apelación_id": 1, "apelacion-id": 1, "{}": 1, "x" * 41: 1, "1abc": 1,
            "apelacion_id": 0,
        }
        for clave, descartados in casos.items():
            d = registro.ejecutar_detallado("obtener_apelacion", {clave: "v"})
            self.assertTrue(d.es_error, clave)
            self.assertEqual(d.codigo_error, ERROR_ARGUMENTOS_NO_ADMITIDOS, clave)
            self.assertEqual(d.argumentos_descartados, descartados, clave)
            self.assertEqual(list(d.argumentos_rechazados), [] if descartados else [clave])
        # Con {} la herramienta funciona.
        ok = registro.ejecutar_detallado("obtener_apelacion", {})
        self.assertFalse(ok.es_error)
        self.assertEqual(json.loads(ok.texto), {"ok": True})

    def test_el_registro_no_contiene_las_claves_ni_los_valores(self):
        secreto_clave, secreto_valor = "clave-privada-77", "valor privado 88"
        turno = respuesta_con_herramientas(*[(n, {secreto_clave: secreto_valor}) for n in TRES])
        turno_b = respuesta_con_herramientas(
            *[(n, {secreto_clave: secreto_valor}) for n in TRES], prefijo="b"
        )
        with self.assertLogs(LOGGER_AGENTE, level="WARNING") as capturado:
            self.correr([turno, turno_b])
        log = "\n".join(capturado.output)
        for prohibido in (secreto_clave, secreto_valor, "comentario ofensivo", "Creo que fue un error"):
            self.assertNotIn(prohibido, log)


class TestA_EsquemasYEjecucion(BaseAgente):
    def test_esquemas_estrictos_y_coherentes_con_lo_que_acepta_el_backend(self):
        mundo = Mundo()
        definiciones = crear_registro_apelacion(mundo.proveedor()).a_api()
        self.assertEqual(len(definiciones), 6)
        for d in definiciones:
            self.assertIs(d["strict"], True, d["name"])
            self.assertEqual(
                d["input_schema"],
                {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            )

    def test_las_tres_herramientas_funcionan_con_objeto_vacio_y_el_ciclo_continua(self):
        guion = [
            respuesta_con_herramientas(*MINIMAS),
            respuesta_con_herramientas(*TODAS[3:], prefijo="b"),
            respuesta_final(recomendacion("APROBAR")),
        ]
        mundo, _, r = self.correr(guion)
        self.assertEqual(r.estado, COMPLETADO)
        llamadas = mundo.cliente.llamadas
        self.assertEqual(len(llamadas), 3)  # el ciclo ReAct siguió tras las herramientas
        # La 2.ª petición al modelo lleva un resultado correcto por herramienta.
        resultados = llamadas[1]["mensajes"][-1]["content"]
        self.assertEqual([x["is_error"] for x in resultados], [False, False, False])
        for x, esperado in zip(resultados, ("obs_1", "obs_2", "obs_3")):
            self.assertIn(esperado, x["content"])
        traza = r.resultado["metadatos"]["traza_herramientas"]
        self.assertEqual([t["herramienta"] for t in traza[:3]], list(TRES))
        self.assertFalse(any(t["error"] for t in traza))

    def test_tras_un_error_el_modelo_recibe_el_aviso_y_se_recupera_con_objeto_vacio(self):
        guion = [
            respuesta_con_herramientas(*[(n, {"": ""}) for n in TRES]),
            respuesta_con_herramientas(*TODAS, prefijo="b"),
            respuesta_final(recomendacion(
                "APROBAR",
                evidencias=[
                    {"observacion": "obs_1", "campo": "estado", "valor": "PENDIENTE"},
                    {"observacion": "obs_2", "campo": "categoria", "valor": "OFG"},
                    {"observacion": "obs_3", "campo": "categoria_reevaluada", "valor": "OFG"},
                ],
            )),
        ]
        mundo, _, r = self.correr(guion)
        self.assertEqual(r.estado, COMPLETADO)
        avisos = mundo.cliente.llamadas[1]["mensajes"][-1]["content"]
        self.assertTrue(all(a["is_error"] for a in avisos))
        self.assertTrue(all("objeto vacío {}" in a["content"] for a in avisos))

    def test_la_validacion_sigue_rechazando_argumentos_invalidos(self):
        herramienta = Herramienta(
            "obtener_incidente", "Prueba con parámetros.", lambda texto: {"t": texto},
            parametros={"texto": {"type": "string", "maxLength": 10}}, requeridos=("texto",),
        )
        registro = RegistroHerramientas([herramienta])
        self.assertIs(herramienta.a_api()["strict"], True)
        casos = [
            ({"texto": "hola", "extra": 1}, ERROR_ARGUMENTOS_NO_ADMITIDOS),  # propiedad adicional
            ({}, ERROR_ARGUMENTOS_INVALIDOS),  # falta el obligatorio
            ({"texto": 5}, ERROR_ARGUMENTOS_INVALIDOS),  # tipo incorrecto
            ({"texto": "x" * 11}, ERROR_ARGUMENTOS_INVALIDOS),  # demasiado largo
            ("no es objeto", ERROR_ARGUMENTOS_INVALIDOS),  # formato
        ]
        for entrada, codigo in casos:
            d = registro.ejecutar_detallado("obtener_incidente", entrada)
            self.assertTrue(d.es_error, entrada)
            self.assertEqual(d.codigo_error, codigo, entrada)
        ok = registro.ejecutar_detallado("obtener_incidente", {"texto": "hola"})
        self.assertFalse(ok.es_error)


class TestA_ConSDKSimulado(_prov.Base):
    """Recorrido completo con la forma de respuesta del SDK de Anthropic."""

    @staticmethod
    def _tool_use(nombres, entrada):
        return SimpleNamespace(
            stop_reason="tool_use",
            content=[
                SimpleNamespace(type="tool_use", id=f"toolu_{i}", name=n, input=dict(entrada))
                for i, n in enumerate(nombres, start=1)
            ],
            usage=SimpleNamespace(input_tokens=100, output_tokens=20,
                                  cache_creation_input_tokens=0, cache_read_input_tokens=0),
        )

    def test_las_definiciones_enviadas_al_proveedor_llevan_strict(self):
        a = self.apelacion_de("sa1")
        real = CLASIFICADOR_REAL(TEXTO_OFENSIVO)
        self.montar(self.guion_completo(real))
        self.assertEqual(self.analizar(a.id).status_code, 200)
        for tool in self.sdk.llamadas[0]["tools"]:
            self.assertIs(tool["strict"], True)
            self.assertIs(tool["input_schema"]["additionalProperties"], False)

    def test_entradas_no_vacias_del_sdk_reproducen_el_fallo_sin_tocar_la_apelacion(self):
        a = self.apelacion_de("sa2")
        malo = self._tool_use(TRES, {"": ""})
        self.montar([malo, malo])
        with self.assertLogs(LOGGER_AGENTE, level="WARNING") as capturado:
            r = self.analizar(a.id)
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["detail"]["codigo_error"], CODIGO_USO_INDEBIDO)
        self.assertIn("argumentos_rechazados=[] argumentos_descartados=1", "\n".join(capturado.output))
        self.assertEqual(self.ap.obtener(a.id).estado, "PENDIENTE")


# ======================================================================
# B. Límites del proveedor real (ControlProveedor) frente a AnalisisStore
# ======================================================================
class TestB_LimitesDelProveedor(_prov.Base):
    def setUp(self):
        super().setUp()
        self.real = CLASIFICADOR_REAL(TEXTO_OFENSIVO)

    def guion(self, n):
        return [m for _ in range(n) for m in self.guion_completo(self.real)]

    def test_valores_predeterminados_finitos_y_coherentes(self):
        with entorno(ENTORNO_VALIDO):
            cfg = cargar_config_anthropic()
        self.assertEqual((cfg.max_analisis_reales, cfg.max_solicitudes), (10, 60))
        self.assertEqual((MAX_ANALISIS_REALES_DEFECTO, MAX_SOLICITUDES_DEFECTO), (10, 60))
        store = AnalisisStore()
        # Igual al cupo diario de AnalisisStore; 6 solicitudes por análisis.
        self.assertEqual(cfg.max_analisis_reales, store._max_por_dia)
        self.assertEqual(cfg.max_solicitudes, cfg.max_analisis_reales * 6)
        # Siguen siendo configurables y acotados.
        with entorno({**ENTORNO_VALIDO, "SOCIALTOX_ANTHROPIC_MAX_REAL_ANALYSES": "3",
                      "SOCIALTOX_ANTHROPIC_MAX_REQUESTS": "18"}):
            cfg = cargar_config_anthropic()
        self.assertEqual((cfg.max_analisis_reales, cfg.max_solicitudes), (3, 18))

    def montar_por_defecto(self, guion, **kw):
        with entorno(ENTORNO_VALIDO):
            cfg = cargar_config_anthropic()
        self.montar(guion, max_analisis=cfg.max_analisis_reales,
                    max_solicitudes=cfg.max_solicitudes, **kw)

    def test_una_segunda_apelacion_distinta_tambien_se_analiza(self):
        a1, a2 = self.apelacion_de("sb1"), self.apelacion_de("sb2")
        self.montar_por_defecto(self.guion(2))
        r1, r2 = self.analizar(a1.id), self.analizar(a2.id)
        self.assertEqual((r1.status_code, r2.status_code), (200, 200), r2.text)
        i = self.control.instantanea()
        self.assertEqual((i["analisis_reales"], i["solicitudes_autorizadas"]), (2, 4))
        self.assertEqual(i["limites"]["max_analisis_reales"], 10)

    def test_cupo_por_apelacion_sigue_vigente(self):
        a = self.apelacion_de("sb3")
        self.montar_por_defecto(self.guion(2))
        self.assertEqual(self.analizar(a.id).status_code, 200)
        self.assertEqual(self.analizar(a.id, {"reanalizar": True}).status_code, 200)
        llamadas = len(self.sdk.llamadas)
        r = self.analizar(a.id, {"reanalizar": True})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["detail"]["limite"], "POR_APELACION")
        self.assertEqual(len(self.sdk.llamadas), llamadas)

    def test_cupo_por_hora_sigue_vigente(self):
        apelaciones = [self.apelacion_de(f"sh{i}") for i in range(4)]
        self.montar_por_defecto(self.guion(3))
        for a in apelaciones[:3]:
            self.assertEqual(self.analizar(a.id).status_code, 200)
        r = self.analizar(apelaciones[3].id)
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["detail"]["limite"], "POR_HORA")
        self.assertIn("Retry-After", r.headers)

    def test_cupo_diario_sigue_vigente_antes_que_el_del_proveedor(self):
        apelaciones = [self.apelacion_de(f"sd{i}") for i in range(11)]
        self.montar_por_defecto(self.guion(10), almacen=AnalisisStore(max_por_hora=50))
        for a in apelaciones[:10]:
            self.assertEqual(self.analizar(a.id).status_code, 200)
        llamadas = len(self.sdk.llamadas)
        r = self.analizar(apelaciones[10].id)
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["detail"]["limite"], "POR_DIA")
        self.assertEqual(len(self.sdk.llamadas), llamadas)  # sin contactar

    def test_el_limite_de_solicitudes_sigue_cortando_y_permite_resolver_a_mano(self):
        a1, a2, a3 = (self.apelacion_de(s) for s in ("sr1", "sr2", "sr3"))
        self.montar(self.guion(2), max_analisis=10, max_solicitudes=3)
        registro = RegistroAuditoria()
        _prov.main.app.dependency_overrides[obtener_registro_auditoria] = lambda: registro
        self.assertEqual(self.analizar(a1.id).status_code, 200)  # 2 solicitudes
        # 3.ª solicitud autorizada; la 4.ª se rechaza a mitad del análisis.
        r2 = self.analizar(a2.id)
        self.assertEqual(r2.status_code, 429)
        self.assertEqual((r2.json()["detail"]["estado"], r2.json()["detail"]["codigo_error"]),
                         (FALLIDO, "LIMITE_LLAMADAS_REALES"))
        # Siguiente: rechazada ANTES de contactar, con mensaje claro.
        llamadas = len(self.sdk.llamadas)
        r3 = self.analizar(a3.id)
        self.assertEqual(r3.status_code, 429)
        self.assertEqual(r3.json()["detail"]["codigo_error"], "LIMITE_LLAMADAS_REALES")
        self.assertIn("antes de contactar al proveedor", r3.json()["detail"]["mensaje"])
        self.assertEqual(len(self.sdk.llamadas), llamadas)
        # La resolución manual (decisión humana con justificación) sigue disponible.
        for a in (a2, a3):
            r = self.http.post(f"{BASE}/{a.id}/resolucion",
                               json={"decision": "APROBADA", "justificacion": JUST}, headers=AUTH)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(self.ap.obtener(a.id).estado, APROBADA)

    def test_el_presupuesto_sigue_protegiendo_con_los_nuevos_topes(self):
        a = self.apelacion_de("sp1")
        from decimal import Decimal
        self.montar_por_defecto([], presupuesto_usd=Decimal("0.0000001"))
        r = self.analizar(a.id)
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["detail"]["codigo_error"], "PRESUPUESTO_AGOTADO")
        self.assertEqual(self.sdk.llamadas, [])


# ======================================================================
# C. Sanción apelada, decisión del moderador y restricción actual
# ======================================================================
class TestC_RestriccionActual(unittest.TestCase):
    JUST = "Revisé el comentario: era una cita, no un insulto dirigido."

    def setUp(self):
        self.ms = ModerationStore()
        self.inc = IncidentesStore()
        self.ap = ApelacionesStore(self.ms, self.inc)

    def sancionar(self, sid, numero, minutos):
        fin = self.ms.aplicar_restriccion(sid, minutos)
        self.ms.registrar_infraccion(sid)
        return self.inc.registrar(
            sid,
            {"comentario": f"comentario {numero}", "categoria_predicha": "OFG",
             "probabilidades": {"OFG": 0.9}, "margen": 0.8},
            {"infracciones": numero, "estado": "RESTRINGIDO", "duracion_minutos": minutos,
             "fecha_fin": fin.isoformat(), "tipo_infraccion": "DIRECTA"},
        )

    def test_aprobar_levanta_la_restriccion_apelada_y_conserva_el_historial(self):
        sid = "sesion-c1"
        inc = self.sancionar(sid, 3, 5)
        a = self.ap.crear(sid, inc.id, "Era una cita.")
        self.assertEqual(self.ap.restriccion_actual(a.id)["es_la_apelada"], True)
        infracciones = self.ms.obtener_infracciones(sid)

        self.ap.aprobar(a.id, "moderador-1", self.JUST)

        self.assertIsNone(self.ms.obtener_restriccion(sid))
        self.assertEqual(self.ap.restriccion_actual(a.id),
                         {"vigente": False, "fecha_fin": None, "es_la_apelada": False})
        self.assertEqual(self.ms.obtener_infracciones(sid), infracciones)  # contadores intactos
        historico = [i for i in self.inc.historial(sid) if i.id == inc.id][0]
        self.assertIsNotNone(historico.fecha_fin_restriccion)  # la sanción histórica se conserva

    def test_una_infraccion_posterior_a_la_aprobacion_sigue_activa(self):
        sid = "sesion-c2"
        inc = self.sancionar(sid, 3, 5)
        a = self.ap.crear(sid, inc.id, "Era una cita.")
        self.ap.aprobar(a.id, "moderador-1", self.JUST)
        nueva = self.sancionar(sid, 4, 15)  # 4.ª infracción tras la aprobación

        actual = self.ap.restriccion_actual(a.id)
        self.assertTrue(actual["vigente"])
        self.assertFalse(actual["es_la_apelada"])
        self.assertEqual(actual["fecha_fin"], nueva.fecha_fin_restriccion)
        self.assertEqual(self.ms.obtener_restriccion(sid), nueva.fecha_fin_restriccion)
        self.assertEqual(self.ap.obtener(a.id).estado, APROBADA)  # la decisión no cambia
        self.assertEqual(self.ms.obtener_infracciones(sid), 2)

    def test_aprobar_una_apelacion_anterior_nunca_elimina_una_restriccion_nueva(self):
        sid = "sesion-c3"
        inc = self.sancionar(sid, 3, 5)
        a = self.ap.crear(sid, inc.id, "Era una cita.")
        nueva = self.sancionar(sid, 4, 15)  # llega otra sanción mientras está PENDIENTE
        with self.assertRaises(Exception):
            self.ap.aprobar(a.id, "moderador-1", self.JUST)
        self.assertEqual(self.ms.obtener_restriccion(sid), nueva.fecha_fin_restriccion)
        self.assertNotEqual(self.ap.obtener(a.id).estado, APROBADA)

    def test_apelacion_inexistente(self):
        self.assertIsNone(self.ap.restriccion_actual("no-existe"))


class TestC_DetalleDelModerador(_prov.Base):
    def test_el_detalle_distingue_sancion_historica_y_restriccion_actual(self):
        sid = "sesion-c4"
        a = self.apelacion_de(sid)
        self.montar([])
        r = self.http.get(f"{BASE}/{a.id}", headers=AUTH)
        self.assertEqual(r.status_code, 200)
        datos = r.json()
        self.assertEqual(datos["restriccion_actual"]["vigente"], True)
        self.assertEqual(datos["restriccion_actual"]["es_la_apelada"], True)
        self.assertEqual(datos["restriccion_actual"]["fecha_fin"],
                         datos["incidente"]["fecha_fin_restriccion"])
        self.assertNotIn("session_id", json.dumps(datos))

        # Aprobada: sin restricción; la fecha histórica del incidente se conserva.
        registro = RegistroAuditoria()
        _prov.main.app.dependency_overrides[obtener_registro_auditoria] = lambda: registro
        r = self.http.post(f"{BASE}/{a.id}/resolucion",
                           json={"decision": "APROBADA", "justificacion": JUST}, headers=AUTH)
        self.assertEqual(r.status_code, 200, r.text)
        datos = self.http.get(f"{BASE}/{a.id}", headers=AUTH).json()
        self.assertEqual(datos["restriccion_actual"],
                         {"vigente": False, "fecha_fin": None, "es_la_apelada": False})
        self.assertIsNotNone(datos["incidente"]["fecha_fin_restriccion"])

        # Infracción posterior: activa y marcada como NO apelada.
        fin = self.ms.aplicar_restriccion(sid, 15)
        datos = self.http.get(f"{BASE}/{a.id}", headers=AUTH).json()
        self.assertEqual(datos["restriccion_actual"]["vigente"], True)
        self.assertEqual(datos["restriccion_actual"]["es_la_apelada"], False)
        self.assertEqual(datos["restriccion_actual"]["fecha_fin"], fin.isoformat())

    def test_el_detalle_sigue_exigiendo_autenticacion(self):
        a = self.apelacion_de("sesion-c5")
        self.montar([])
        self.assertEqual(self.http.get(f"{BASE}/{a.id}").status_code, 401)


if __name__ == "__main__":
    unittest.main()
