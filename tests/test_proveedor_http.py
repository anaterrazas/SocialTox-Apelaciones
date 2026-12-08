"""Etapa 2E: el cliente real de Anthropic (con un SDK SIMULADO, sin red)
integrado en la API real. Verifica los límites de llamadas reales, el
presupuesto y que nada de esto altere las garantías del agente.
"""

import json
import os
import unittest
from decimal import Decimal
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from api.analisis_store import AnalisisStore
from api.apelaciones_store import ApelacionesStore
from api.cliente_anthropic import ClienteAnthropic, ControlProveedor
from api.incidentes_store import IncidentesStore
from api.limitador_frecuencia import LimitadorFrecuencia
from api.moderation_store import ModerationStore
from api.rutas_apelaciones import (
    obtener_apelaciones_store,
    obtener_incidentes_store,
    obtener_servicio_agente,
)
from api.servicio_agente import ServicioAgente, servicio_agente_global

from tests.test_agente_integracion_api import (
    AUTH,
    BASE,
    CLASIFICADOR_REAL,
    ENV,
    TEXTO_OFENSIVO,
    recomendacion,
)
from tests.test_cliente_anthropic import (
    CLAVE_FICTICIA,
    SDKFalso,
    msg_herramientas,
    msg_texto,
    parametros,
)

RUTA = "/api/apelaciones/orientar"
USO = "/api/moderador/proveedor-llm/uso"
TRES = ("obtener_apelacion", "obtener_incidente", "reevaluar_comentario",
        "obtener_historial_sesion", "consultar_politica_sancion")  # el caso exige las 5
main = None


def setUpModule():
    global main
    with patch.dict(os.environ, ENV):
        import api.main as modulo

        main = modulo


class Base(unittest.TestCase):
    def setUp(self):
        p = patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(main.app.dependency_overrides.clear)
        self.ms = ModerationStore()
        self.inc = IncidentesStore()
        self.ap = ApelacionesStore(self.ms, self.inc)

    def apelacion_de(self, sid):
        fin = self.ms.aplicar_restriccion(sid, 5)
        self.ms.registrar_infraccion(sid)
        self.ms.registrar_infraccion(sid)
        inc = self.inc.registrar(
            sid, CLASIFICADOR_REAL(TEXTO_OFENSIVO),
            {"infracciones": 2, "estado": "RESTRINGIDO", "duracion_minutos": 5,
             "fecha_fin": fin.isoformat(), "tipo_infraccion": "DIRECTA"},
        )
        return self.ap.crear(sid, inc.id, "Creo que fue un error")

    def montar(self, guion=(), *, triaje=False, limitador=None, almacen=None, **kw_control):
        kw_control.setdefault("max_analisis", 1)
        kw_control.setdefault("max_solicitudes", 10)
        self.sdk = SDKFalso(guion)
        self.control = ControlProveedor(triaje_habilitado=triaje, **kw_control)
        self.cliente = ClienteAnthropic(sdk=self.sdk, parametros=parametros(), control=self.control)
        self.clasif = Mock(wraps=CLASIFICADOR_REAL)
        self.analisis = almacen or AnalisisStore()
        self.servicio = ServicioAgente(
            incidentes=self.inc, moderacion=self.ms, analisis=self.analisis,
            clasificador=self.clasif, cliente=self.cliente,
            limitador=limitador or LimitadorFrecuencia(),
        )
        ov = main.app.dependency_overrides
        ov[obtener_apelaciones_store] = lambda: self.ap
        ov[obtener_incidentes_store] = lambda: self.inc
        ov[obtener_servicio_agente] = lambda: self.servicio
        self.http = TestClient(main.app)

    def analizar(self, id_, cuerpo=None, headers=AUTH):
        kw = {} if cuerpo is None else {"json": cuerpo}
        return self.http.post(f"{BASE}/{id_}/analisis", headers=headers, **kw)

    def guion_completo(self, real):
        return [msg_herramientas(*TRES, entrada=900, salida=40),
                msg_texto(json.dumps(recomendacion(real)), entrada=2500, salida=180)]


class TestAnalisisConProveedorReal(Base):
    def test_el_servidor_arranca_con_el_proveedor_desactivado(self):
        # api.main se importó con SOCIALTOX_ANTHROPIC_ENABLED=false (tests/__init__):
        # no hay cliente, no hubo conexión y el análisis queda en modo seguro (503).
        servicio = servicio_agente_global()
        self.assertFalse(servicio.disponible)
        self.assertIsNone(servicio.uso_proveedor())

    def test_analisis_real_simulado_completo_y_registro_de_uso(self):
        a = self.apelacion_de("s1")
        real = CLASIFICADOR_REAL(TEXTO_OFENSIVO)
        self.montar(self.guion_completo(real))
        r = self.analizar(a.id)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["analisis"]["resultado"]["recomendacion"], "RECHAZAR")
        self.assertEqual(self.ap.obtener(a.id).estado, "PENDIENTE")  # el LLM solo recomienda
        # Solo se ofrecieron las seis herramientas de lectura.
        nombres = {t["name"] for t in self.sdk.llamadas[0]["tools"]}
        self.assertEqual(len(nombres), 6)
        self.assertFalse(nombres & {"aprobar_apelacion", "rechazar_apelacion", "levantar_restriccion"})
        i = self.control.instantanea()
        self.assertEqual((i["solicitudes_autorizadas"], i["analisis_reales"]), (2, 1))
        self.assertEqual((i["tokens_entrada"], i["tokens_salida"]), (3400, 220))
        self.assertEqual(Decimal(i["costo_estimado_usd"]), Decimal("0.000450"))  # 340+110 por millón

    def test_19_un_resultado_en_cache_no_llama_al_proveedor(self):
        a = self.apelacion_de("s2")
        real = CLASIFICADOR_REAL(TEXTO_OFENSIVO)
        self.montar(self.guion_completo(real))
        self.assertEqual(self.analizar(a.id).status_code, 200)
        llamadas = len(self.sdk.llamadas)
        r = self.analizar(a.id)  # sin texto, mismo análisis vigente
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["desde_cache"])
        self.assertEqual(len(self.sdk.llamadas), llamadas)
        self.assertEqual(self.control.instantanea()["solicitudes_autorizadas"], 2)

    def test_primera_activacion_solo_permite_un_analisis_real(self):
        a1, a2 = self.apelacion_de("s3"), self.apelacion_de("s4")
        real = CLASIFICADOR_REAL(TEXTO_OFENSIVO)
        self.montar(self.guion_completo(real))
        self.assertEqual(self.analizar(a1.id).status_code, 200)
        llamadas = len(self.sdk.llamadas)
        r = self.analizar(a2.id)
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["detail"]["codigo_error"], "LIMITE_LLAMADAS_REALES")
        self.assertEqual(len(self.sdk.llamadas), llamadas)  # rechazado ANTES de contactar
        self.assertEqual(self.ap.obtener(a2.id).estado, "PENDIENTE")

    def test_presupuesto_agotado_responde_429_sin_contactar(self):
        a = self.apelacion_de("s5")
        self.montar([], presupuesto_usd=Decimal("0.0000001"))
        r = self.analizar(a.id)
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["detail"]["codigo_error"], "PRESUPUESTO_AGOTADO")
        self.assertEqual(self.sdk.llamadas, [])

    def test_20_un_fallo_del_proveedor_deja_la_apelacion_pendiente(self):
        import anthropic

        from tests.test_cliente_anthropic import PETICION

        a = self.apelacion_de("s6")
        self.montar([anthropic.APIConnectionError(request=PETICION)])
        r = self.analizar(a.id)
        self.assertEqual(r.status_code, 502)
        d = r.json()["detail"]
        self.assertEqual((d["estado"], d["codigo_error"]), ("FALLIDO", "PROVEEDOR_CONEXION"))
        self.assertNotIn("INSUFICIENTE", r.text)  # FALLIDO no es INSUFICIENTE
        self.assertEqual(self.ap.obtener(a.id).estado, "PENDIENTE")
        self.assertEqual(len(self.sdk.llamadas), 1)  # sin reintentos

    def test_21_el_agente_no_puede_ejecutar_operaciones_administrativas(self):
        a = self.apelacion_de("s7")
        peticion = msg_herramientas("aprobar_apelacion", "levantar_restriccion")
        self.montar([peticion] * 4)
        antes = (self.ap.obtener(a.id).estado, dict(self.ms.restricciones))
        r = self.analizar(a.id)
        self.assertIn(r.status_code, (200, 502))
        despues = (self.ap.obtener(a.id).estado, dict(self.ms.restricciones))
        self.assertEqual(antes, despues)
        self.assertEqual(despues[0], "PENDIENTE")

    def test_22_los_endpoints_conservan_autenticacion_y_limites(self):
        a = self.apelacion_de("s8")
        self.montar([], limitador=LimitadorFrecuencia(max_por_minuto=1))
        for headers in ({}, {"Authorization": "Bearer incorrecto"}):
            self.assertEqual(self.analizar(a.id, headers=headers).status_code, 401)
            self.assertEqual(self.http.get(USO, headers=headers).status_code, 401)
        self.assertEqual(self.sdk.llamadas, [])

    def test_endpoint_de_uso_no_expone_secretos(self):
        a = self.apelacion_de("s9")
        real = CLASIFICADOR_REAL(TEXTO_OFENSIVO)
        self.montar(self.guion_completo(real))
        self.analizar(a.id)
        r = self.http.get(USO, headers=AUTH)
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["proveedor_real_activo"])
        self.assertEqual(d["tokens_entrada"], 3400)
        for prohibido in (CLAVE_FICTICIA, "sk-ant", "api_key", ENV["SOCIALTOX_MODERATOR_TOKEN"]):
            self.assertNotIn(prohibido, r.text)
        self.assertIn("estimaci", d["nota"])


class TestRechazoPrevioNoConsumeIntentos(Base):
    """Distingue: analisis ejecutado / rechazo local previo / fallo real."""

    def test_6_un_rechazo_previo_no_consume_intento_ni_cupo(self):
        a1, a2 = self.apelacion_de("r1"), self.apelacion_de("r2")
        real = CLASIFICADOR_REAL(TEXTO_OFENSIVO)
        self.montar(self.guion_completo(real))  # el proveedor solo admite 1 análisis
        self.assertEqual(self.analizar(a1.id).status_code, 200)
        llamadas = len(self.sdk.llamadas)
        for _ in range(6):  # más reintentos que el cupo por hora (3) del almacén
            r = self.analizar(a2.id)
            self.assertEqual(r.status_code, 429)
            d = r.json()["detail"]
            self.assertEqual(d["codigo_error"], "LIMITE_LLAMADAS_REALES")  # nunca POR_HORA
            self.assertNotIn("analisis", d)
            self.assertNotIn("FALLIDO", r.text)
        self.assertEqual(len(self.sdk.llamadas), llamadas)  # nunca se contactó
        self.assertEqual(self.analisis.historial(a2.id), ())  # no hay intento registrado
        self.assertEqual(self.analisis.uso_actual()["ultima_hora"], 1)  # solo el de a1
        self.assertEqual(self.http.get(f"{BASE}/{a2.id}/analisis", headers=AUTH).status_code, 404)

    def test_presupuesto_rechazado_antes_de_llamar_tampoco_deja_rastro(self):
        a = self.apelacion_de("r3")
        self.montar([], presupuesto_usd=Decimal("0.0000001"))
        r = self.analizar(a.id)
        self.assertEqual((r.status_code, r.json()["detail"]["codigo_error"]), (429, "PRESUPUESTO_AGOTADO"))
        self.assertEqual(self.analisis.historial(a.id), ())
        self.assertEqual(dict(self.analisis.uso_actual()), {"ultima_hora": 0, "ultimo_dia": 0})

    def test_7_nunca_queda_un_analisis_en_curso_abandonado(self):
        a = self.apelacion_de("r4")
        self.montar([], presupuesto_usd=Decimal("0.0000001"))
        self.assertEqual(self.analizar(a.id).status_code, 429)
        self.assertIsNone(self.analisis.obtener(a.id))  # ni EN_CURSO ni nada

    def test_el_mismo_almacen_permite_reintentar_tras_el_rechazo(self):
        a = self.apelacion_de("r5")
        self.montar([], presupuesto_usd=Decimal("0.0000001"))
        self.assertEqual(self.analizar(a.id).status_code, 429)
        almacen = self.analisis
        real = CLASIFICADOR_REAL(TEXTO_OFENSIVO)
        self.montar(self.guion_completo(real))
        self.servicio._analisis = almacen  # mismo almacén, cliente con presupuesto suficiente
        r = self.analizar(a.id)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["analisis"]["intento"], 1)  # el rechazo no gastó el intento 1

    def test_un_fallo_real_del_proveedor_sigue_consumiendo_intento(self):
        import anthropic

        from tests.test_cliente_anthropic import PETICION

        a = self.apelacion_de("r6")
        self.montar([anthropic.APIConnectionError(request=PETICION)])
        self.assertEqual(self.analizar(a.id).status_code, 502)
        h = self.analisis.historial(a.id)
        self.assertEqual((len(h), h[0].estado, h[0].codigo_error), (1, "FALLIDO", "PROVEEDOR_CONEXION"))
        self.assertEqual(self.analisis.uso_actual()["ultima_hora"], 1)

    def test_un_rechazo_despues_de_contactar_al_proveedor_si_queda_como_fallido(self):
        a = self.apelacion_de("r7")
        self.montar([msg_herramientas(*TRES)], max_solicitudes=1)  # la 2.ª llamada se rechaza
        r = self.analizar(a.id)
        self.assertEqual(r.status_code, 429)  # código de límite, pero el análisis sí se ejecutó
        d = r.json()["detail"]
        self.assertEqual((d["estado"], d["codigo_error"]), ("FALLIDO", "LIMITE_LLAMADAS_REALES"))
        self.assertEqual(len(self.sdk.llamadas), 1)  # ya se había contactado
        self.assertEqual(self.analisis.obtener(a.id).estado, "FALLIDO")

    def test_concurrencia_un_analisis_real_y_el_resto_sin_rastro(self):
        import threading

        n = 16
        apelaciones = [self.apelacion_de(f"c{k}") for k in range(n)]
        real = CLASIFICADOR_REAL(TEXTO_OFENSIVO)
        # Cupos del almacén holgados: un rechazo previo reclama y descarta el intento
        # un instante, y ese paso transitorio cuenta para el límite por hora.
        self.montar(self.guion_completo(real), almacen=AnalisisStore(max_por_hora=100, max_por_dia=100))
        barrera = threading.Barrier(n)
        estados = []

        def trabajo(id_):
            cli = TestClient(main.app)
            barrera.wait(timeout=20)
            r = cli.post(f"{BASE}/{id_}/analisis", headers=AUTH)
            estados.append((r.status_code, (r.json().get("detail") or {}).get("codigo_error") if r.status_code != 200 else None))

        hilos = [threading.Thread(target=trabajo, args=(a.id,)) for a in apelaciones]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(timeout=60)
        self.assertEqual(sum(1 for e in estados if e[0] == 200), 1)
        self.assertEqual(sum(1 for e in estados if e == (429, "LIMITE_LLAMADAS_REALES")), n - 1)
        con_rastro = [a.id for a in apelaciones if self.analisis.obtener(a.id) is not None]
        self.assertEqual(len(con_rastro), 1)
        self.assertEqual(self.analisis.obtener(con_rastro[0]).estado, "COMPLETADO")
        self.assertEqual(self.analisis.uso_actual()["ultima_hora"], 1)
        self.assertEqual(len(self.sdk.llamadas), 2)  # un solo análisis real (2 iteraciones)


class TestTriajeRealDeshabilitado(Base):
    def test_17_una_solicitud_incompleta_no_llama_al_proveedor(self):
        self.montar([])
        for cuerpo in ({}, {"texto": "   "}):
            r = TestClient(main.app).post(RUTA, json=cuerpo)
            self.assertEqual((r.status_code, r.json()["accion"]), (200, "SOLICITAR_INFORMACION"))
        self.assertEqual(self.sdk.llamadas, [])

    def test_18_con_triaje_real_deshabilitado_nada_fuera_de_alcance_llama(self):
        a = self.apelacion_de("s10")
        self.montar([msg_texto('{"accion": "FUERA_DE_ALCANCE"}')])
        r = TestClient(main.app).post(RUTA, json={"texto": "dame una receta"})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["detail"]["codigo_error"], "TRIAJE_REAL_DESHABILITADO")
        r = self.analizar(a.id, {"texto": "dame una receta"})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(self.sdk.llamadas, [])
        self.assertEqual(self.ap.obtener(a.id).estado, "PENDIENTE")
        self.assertEqual(self.analisis.uso_actual()["ultima_hora"], 0)

    def test_18b_con_triaje_habilitado_un_fuera_de_alcance_no_cuenta_como_analisis(self):
        self.montar([msg_texto('{"accion": "FUERA_DE_ALCANCE"}', entrada=300, salida=10)], triaje=True)
        r = TestClient(main.app).post(RUTA, json={"texto": "dame una receta"})
        self.assertEqual((r.status_code, r.json()["accion"]), (200, "FUERA_DE_ALCANCE"))
        i = self.control.instantanea()
        self.assertEqual((i["solicitudes_autorizadas"], i["analisis_reales"]), (1, 0))
        self.assertNotIn("tools", self.sdk.llamadas[0])  # el triaje no ofrece herramientas
        self.assertEqual(self.sdk.llamadas[0]["max_tokens"], 128)  # tope del triaje

    def test_con_triaje_habilitado_el_analisis_posterior_cuenta_un_solo_analisis(self):
        a = self.apelacion_de("s11")
        real = CLASIFICADOR_REAL(TEXTO_OFENSIVO)
        self.montar([msg_texto('{"accion": "ANALIZAR"}')] + self.guion_completo(real), triaje=True)
        r = self.analizar(a.id, {"texto": "revisa esta apelación"})
        self.assertEqual(r.status_code, 200, r.text)
        i = self.control.instantanea()
        self.assertEqual((i["solicitudes_autorizadas"], i["analisis_reales"]), (3, 1))


if __name__ == "__main__":
    unittest.main()
