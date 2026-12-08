"""Etapa 4F: recomendación asistida por IA y resolución humana de apelaciones.

Aplicación real (`api.main.app`) con stores, servicio y registro de auditoría
sustituidos por instancias de prueba. Clasificador ORIGINAL y cliente LLM
SIMULADO: sin red, sin Anthropic, sin créditos.
"""

import ast
import copy
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from src.models.offendes_moderacion import analizar_comentario as CLASIFICADOR_REAL

from api import sesion_moderador as sm
from api.agente import ClienteLLMSimulado
from api.agente.cliente_llm import ErrorProveedor, respuesta_con_herramientas, respuesta_final
from api.agente.herramientas import NOMBRES_PERMITIDOS
from api.analisis_store import AnalisisStore
from api.apelaciones_store import (
    ApelacionesStore,
    ApelacionYaResueltaError,
    JustificacionInvalidaError,
)
from api.auditoria_apelaciones import (
    INSUFICIENTE,
    LIMITADA,
    SUFICIENTE,
    RegistroAuditoria,
)
from api.incidentes_store import IncidentesStore
from api.moderation_store import ModerationStore
from api.rutas_apelaciones import (
    obtener_apelaciones_store,
    obtener_incidentes_store,
    obtener_registro_auditoria,
    obtener_servicio_agente,
)
from api.servicio_agente import ServicioAgente

RAIZ = Path(__file__).resolve().parent.parent
TOKEN = "tok-resolucion-" + "r" * 30
MODERADOR = "moderador-4f"
PASSWORD = "password-del-moderador-4f-pruebas"
SECRETO = "secreto-de-sesion-4f-pruebas-" + "x" * 8
ENV = {
    "SOCIALTOX_SESSION_SECRET": SECRETO,
    "SOCIALTOX_MODERATOR_TOKEN": TOKEN,
    "SOCIALTOX_MODERATOR_ID": MODERADOR,
    "SOCIALTOX_MODERATOR_PASSWORD": PASSWORD,
}
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ORIGEN = "http://localhost:5173"
BASE = "/api/moderador/apelaciones"
TEXTO = "eres un tonto y nadie te quiere"
JUST = "Revisé el comentario y el contexto: la restricción es proporcionada."

main = None


def setUpModule():
    global main
    with patch.dict(os.environ, ENV):
        import api.main as modulo

        main = modulo


def ev(obs, campo, valor):
    return {"observacion": obs, "campo": campo, "valor": valor}


def turno_completo():
    return respuesta_con_herramientas(
        ("obtener_apelacion", {}), ("obtener_incidente", {}), ("reevaluar_comentario", {}),
        ("obtener_historial_sesion", {}), ("consultar_politica_sancion", {}),
    )


def final(res, rec="RECHAZAR", limitaciones=None):
    cat = res["categoria_predicha"]
    return respuesta_final({
        "recomendacion": rec,
        "fundamentos": "La reevaluación coincide con la categoría original.",
        "evidencias": [
            ev("obs_2", "categoria", cat),
            ev("obs_3", "categoria_reevaluada", cat),
        ],
        "limitaciones": ["La reevaluación usa el mismo clasificador."] if limitaciones is None else limitaciones,
    })


def insuficiente():
    return respuesta_final({
        "recomendacion": "INSUFICIENTE",
        "fundamentos": "No hay datos suficientes para respaldar una decisión.",
        "evidencias": [],
        "limitaciones": ["El motivo no aporta información verificable."],
    })


class Base(unittest.TestCase):
    def setUp(self):
        p = patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(main.app.dependency_overrides.clear)
        self.ms = ModerationStore()
        self.inc = IncidentesStore()
        self.ap = ApelacionesStore(self.ms, self.inc)
        self.registro = RegistroAuditoria()
        self.reales = {}

    def crear(self, sid="sesion-4f-a", texto=TEXTO):
        if texto not in self.reales:
            self.reales[texto] = CLASIFICADOR_REAL(texto)
        res = self.reales[texto]
        fin = self.ms.aplicar_restriccion(sid, 5)
        self.ms.registrar_infraccion(sid)
        self.ms.registrar_infraccion(sid)
        inc = self.inc.registrar(
            sid, res,
            {"infracciones": 2, "estado": "RESTRINGIDO", "duracion_minutos": 5,
             "fecha_fin": fin.isoformat(), "tipo_infraccion": "DIRECTA"},
        )
        return self.ap.crear(sid, inc.id, "Creo que fue un error"), res

    def montar(self, guion=(), *, cliente="simulado", clasificador=None):
        self.clasif = clasificador or Mock(wraps=CLASIFICADOR_REAL)
        self.cliente = ClienteLLMSimulado(list(guion)) if cliente == "simulado" else cliente
        self.analisis = AnalisisStore()
        self.servicio = ServicioAgente(
            incidentes=self.inc, moderacion=self.ms, analisis=self.analisis,
            clasificador=self.clasif, cliente=self.cliente,
        )
        o = main.app.dependency_overrides
        o[obtener_apelaciones_store] = lambda: self.ap
        o[obtener_incidentes_store] = lambda: self.inc
        o[obtener_servicio_agente] = lambda: self.servicio
        o[obtener_registro_auditoria] = lambda: self.registro
        self.http = TestClient(main.app)

    def recomendar(self, id_, headers=AUTH, **kw):
        return self.http.post(f"{BASE}/{id_}/recomendacion", headers=headers, **kw)

    def resolver(self, id_, decision="RECHAZADA", justificacion=JUST, headers=AUTH, **extra):
        cuerpo = {"decision": decision, "justificacion": justificacion, **extra}
        return self.http.post(f"{BASE}/{id_}/resolucion", json=cuerpo, headers=headers)

    def foto(self):
        return copy.deepcopy((
            self.ms.infracciones, self.ms.restricciones, self.ms.advertencias_vulgaridad,
            dict(self.inc._por_sesion), self.ap._por_id,
        ))


# ======================================================================
class TestRecomendacion(Base):
    def test_apelacion_pendiente_valida_devuelve_la_recomendacion(self):
        a, res = self.crear()
        self.montar([turno_completo(), final(res)])
        r = self.recomendar(a.id)
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(d["apelacion_id"], a.id)
        self.assertEqual(d["decision_sugerida"], "RECHAZAR")
        self.assertTrue(d["justificacion_sugerida"])
        self.assertTrue(d["evidencias"])
        self.assertIn(d["suficiencia"], (SUFICIENTE, LIMITADA, INSUFICIENTE))
        self.assertIsInstance(d["limitaciones"], list)
        self.assertTrue(d["requiere_decision_humana"])
        self.assertFalse(d["apelacion_modificada"])
        self.assertEqual((d["proveedor"], d["modelo"]), ("simulado", None))
        # Sin puntuaciones inventadas ni razonamiento privado.
        claves = set(d) | {k for v in d.values() if isinstance(v, dict) for k in v}
        for prohibido in ("puntuacion", "score", "confianza", "probabilidad_acierto", "razonamiento"):
            self.assertFalse([k for k in claves if prohibido in k.lower()], prohibido)
        # Queda registrada en la auditoría (separada de las decisiones).
        self.assertEqual([x.id for x in self.registro.recomendaciones(a.id)], [d["recomendacion_id"]])
        self.assertEqual(self.registro.decisiones(a.id), [])

    def test_evidencia_suficiente_y_limitada(self):
        a, res = self.crear()
        self.montar([turno_completo(), final(res, limitaciones=[])])
        d = self.recomendar(a.id).json()
        self.assertEqual(d["suficiencia"], SUFICIENTE)
        b, res_b = self.crear(sid="sesion-4f-b")
        self.montar([turno_completo(), final(res_b)])
        self.assertEqual(self.recomendar(b.id).json()["suficiencia"], LIMITADA)

    def test_regresion_cita_inexacta_cuenta_como_no_verificable(self):
        # Caso real: el modelo cita el comentario del usuario de forma
        # inexacta. El agente la descarta y devuelve un CONTEO (int); antes
        # el registro lo trataba como lista y la ruta respondía 500.
        a, res = self.crear()
        cat = res["categoria_predicha"]
        self.montar([turno_completo(), respuesta_final({
            "recomendacion": "RECHAZAR",
            "fundamentos": "La reevaluación coincide con la categoría original.",
            "evidencias": [
                ev("obs_2", "categoria", cat),
                ev("obs_3", "categoria_reevaluada", cat),
                ev("obs_2", "comentario", "una cita que no coincide con el comentario"),
            ],
            "limitaciones": [],
        })])
        r = self.recomendar(a.id)
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(d["evidencias_no_verificables"], 1)
        self.assertIsInstance(d["evidencias_no_verificables"], int)
        self.assertEqual(d["suficiencia"], LIMITADA)
        self.assertEqual(d["decision_sugerida"], "RECHAZAR")
        self.assertNotIn("comentario", {e["campo"] for e in d["evidencias"]})  # no es evidencia
        self.assertTrue(any("omitieron 1 cita" in x for x in d["limitaciones"]))
        self.assertIn("descartó", d["naturaleza"]["evidencias_no_verificables"])
        # El resultado en caché se vuelve a servir y consultar sin error.
        r2 = self.recomendar(a.id)
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertTrue(r2.json()["desde_cache"])
        self.assertEqual(r2.json()["recomendacion_id"], d["recomendacion_id"])
        self.assertEqual(r2.json()["evidencias_no_verificables"], 1)
        self.assertEqual(self.cliente.numero_llamadas, 2)  # sin llamadas nuevas al modelo
        g = self.http.get(f"{BASE}/{a.id}/recomendacion", headers=AUTH)
        self.assertEqual((g.status_code, g.json()["evidencias_no_verificables"]), (200, 1))
        aud = self.http.get(f"{BASE}/{a.id}/auditoria", headers=AUTH)
        self.assertEqual(aud.status_code, 200)
        self.assertEqual(aud.json()["recomendaciones_ia"][0]["evidencias_no_verificables"], 1)
        self.assertEqual(self.ap.obtener(a.id).estado, "PENDIENTE")

    def test_cero_citas_omitidas(self):
        a, res = self.crear()
        self.montar([turno_completo(), final(res, limitaciones=[])])
        d = self.recomendar(a.id).json()
        self.assertEqual(d["evidencias_no_verificables"], 0)
        self.assertIsInstance(d["evidencias_no_verificables"], int)
        self.assertEqual(d["suficiencia"], SUFICIENTE)

    def test_conteo_de_omitidas_robusto_ante_valores_inesperados(self):
        from api.auditoria_apelaciones import evaluar_suficiencia
        base = {"recomendacion": "APROBAR", "limitaciones": []}
        for valor, esperado in ((None, SUFICIENTE), (0, SUFICIENTE), (2, LIMITADA),
                                (True, SUFICIENTE), ("3", SUFICIENTE), ([], SUFICIENTE)):
            self.assertEqual(evaluar_suficiencia({**base, "evidencias_omitidas": valor}), esperado, valor)

    def test_evidencia_insuficiente_no_inventa_decision(self):
        a, _ = self.crear()
        self.montar([turno_completo(), insuficiente()])
        r = self.recomendar(a.id)
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertIsNone(d["decision_sugerida"])
        self.assertEqual(d["suficiencia"], INSUFICIENTE)
        self.assertTrue(d["limitaciones"])

    def test_la_cache_reutiliza_el_analisis_y_la_recomendacion(self):
        a, res = self.crear()
        self.montar([turno_completo(), final(res)])
        p1 = self.recomendar(a.id).json()
        p2 = self.recomendar(a.id).json()
        self.assertTrue(p2["desde_cache"])
        self.assertEqual(p1["recomendacion_id"], p2["recomendacion_id"])
        self.assertEqual(self.cliente.numero_llamadas, 2)  # sin llamadas nuevas
        self.assertEqual(len(self.registro.recomendaciones(a.id)), 1)
        g = self.http.get(f"{BASE}/{a.id}/recomendacion", headers=AUTH)
        self.assertEqual(g.json()["recomendacion_id"], p1["recomendacion_id"])

    def test_inexistente_404(self):
        self.montar()
        for id_ in ("00000000-0000-0000-0000-000000000000", "no-es-un-uuid"):
            self.assertEqual(self.recomendar(id_).status_code, 404)
            self.assertEqual(self.http.get(f"{BASE}/{id_}/recomendacion", headers=AUTH).status_code, 404)

    def test_ya_resuelta_409(self):
        a, _ = self.crear()
        self.montar()
        self.ap.resolver(a.id, "RECHAZADA", MODERADOR, "motivo")
        r = self.recomendar(a.id)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.cliente.numero_llamadas, 0)

    def test_sin_autenticar(self):
        a, _ = self.crear()
        self.montar()
        for headers in ({}, {"Authorization": "Bearer incorrecto"}):
            self.assertEqual(self.recomendar(a.id, headers=headers).status_code, 401)
        self.assertEqual(self.cliente.numero_llamadas, 0)
        self.assertEqual(self.registro.recomendaciones(a.id), [])

    def test_error_del_clasificador(self):
        a, _ = self.crear()
        self.montar([turno_completo()], clasificador=Mock(side_effect=RuntimeError("modelo roto")))
        antes = self.foto()
        r = self.recomendar(a.id)
        self.assertEqual(r.status_code, 503, r.text)
        self.assertNotIn("modelo roto", r.text)
        self.assertEqual(self.registro.recomendaciones(a.id), [])
        self.assertEqual(self.foto(), antes)

    def test_claude_deshabilitado_permite_resolucion_manual(self):
        a, _ = self.crear()
        self.montar(cliente=None)
        r = self.recomendar(a.id)
        self.assertEqual(r.status_code, 503)
        self.assertTrue(r.json()["detail"]["resolucion_manual_disponible"])
        m = self.resolver(a.id, "RECHAZADA")
        self.assertEqual(m.status_code, 200, m.text)
        dec = m.json()["decision"]
        self.assertIsNone(dec["recomendacion_id"])
        self.assertIsNone(dec["coincide_con_ia"])

    def test_error_del_proveedor_sin_reintentos(self):
        a, _ = self.crear()
        self.montar([ErrorProveedor("PROVEEDOR_CONEXION"), turno_completo()])
        antes = self.foto()
        r = self.recomendar(a.id)
        self.assertGreaterEqual(r.status_code, 500)
        self.assertEqual(r.json()["detail"]["codigo_error"], "PROVEEDOR_CONEXION")
        self.assertEqual(self.cliente.numero_llamadas, 1)  # sin reintento automático
        self.assertEqual(self.registro.recomendaciones(a.id), [])
        self.assertEqual(self.foto(), antes)

    def test_respuesta_invalida_del_modelo(self):
        a, _ = self.crear()
        self.montar([respuesta_final("recomiendo aprobar")])
        antes = self.foto()
        r = self.recomendar(a.id)
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["detail"]["codigo_error"], "RESPUESTA_INVALIDA")
        self.assertEqual(self.registro.recomendaciones(a.id), [])
        self.assertEqual(self.foto(), antes)

    def test_la_recomendacion_no_modifica_la_apelacion(self):
        a, res = self.crear()
        self.montar([turno_completo(), final(res, rec="APROBAR")])
        antes = self.foto()
        self.assertEqual(self.recomendar(a.id).status_code, 200)
        self.assertEqual(self.foto(), antes)
        self.assertEqual(self.ap.obtener(a.id).estado, "PENDIENTE")

    def test_sin_llamadas_reales_a_anthropic(self):
        from api.servicio_agente import servicio_agente_global
        self.assertFalse(servicio_agente_global().disponible)  # proveedor real deshabilitado
        self.assertEqual(os.environ.get("SOCIALTOX_ANTHROPIC_ENABLED"), "false")
        a, res = self.crear()
        self.montar([turno_completo(), final(res)])
        self.assertIsInstance(self.cliente, ClienteLLMSimulado)
        self.assertEqual(self.recomendar(a.id).json()["proveedor"], "simulado")


# ======================================================================
class TestResolucion(Base):
    def setUp(self):
        super().setUp()
        self.a, self.res = self.crear()
        self.sid = self.a.session_id
        self.montar([turno_completo(), final(self.res)])

    def test_aprobar_con_justificacion(self):
        r = self.resolver(self.a.id, "APROBADA")
        self.assertEqual(r.status_code, 200, r.text)
        ap = r.json()["apelacion"]
        self.assertEqual((ap["estado"], ap["moderador_id"], ap["justificacion"]), ("APROBADA", MODERADOR, JUST))
        self.assertIsNone(self.ms.restricciones.get(self.sid))

    def test_rechazar_con_justificacion_mantiene_restriccion_e_historial(self):
        fin = self.ms.restricciones[self.sid]
        r = self.resolver(self.a.id, "RECHAZADA", "  Comentario claramente ofensivo.  ")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["apelacion"]["justificacion"], "Comentario claramente ofensivo.")
        self.assertEqual(self.ms.restricciones[self.sid], fin)
        self.assertEqual(self.ms.obtener_infracciones(self.sid), 2)
        self.assertEqual(len(self.inc.historial(self.sid)), 1)
        # "no_misma": no se puede volver a apelar el mismo incidente.
        with self.assertRaises(Exception):
            self.ap.crear(self.sid, self.a.incidente_id, "otra vez")

    def test_justificaciones_invalidas(self):
        for just in ("", "   \n\t ", "x" * 1001):
            r = self.resolver(self.a.id, "APROBADA", just)
            self.assertEqual(r.status_code, 422, just[:5])
        for just in (None, 123, ["texto"]):
            self.assertEqual(self.resolver(self.a.id, "APROBADA", just).status_code, 422)
        self.assertEqual(self.resolver(self.a.id, "APROBADA", "x" * 1000).status_code, 200)

    def test_justificacion_invalida_no_cambia_nada(self):
        antes = self.foto()
        self.assertEqual(self.resolver(self.a.id, "APROBADA", "   ").status_code, 422)
        self.assertEqual(self.foto(), antes)
        self.assertEqual(self.registro.decisiones(self.a.id), [])

    def test_decision_invalida(self):
        for decision in ("APROBAR", "aprobada", "EXPIRADA", "PENDIENTE", "", None, 1):
            self.assertEqual(self.resolver(self.a.id, decision).status_code, 422, decision)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "PENDIENTE")

    def test_inexistente(self):
        for id_ in ("00000000-0000-0000-0000-000000000000", "xx"):
            self.assertEqual(self.resolver(id_).status_code, 404)

    def test_ya_resuelta_no_se_resuelve_dos_veces(self):
        self.assertEqual(self.resolver(self.a.id, "RECHAZADA").status_code, 200)
        r = self.resolver(self.a.id, "APROBADA")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "RECHAZADA")
        self.assertIsNotNone(self.ms.restricciones.get(self.sid))
        self.assertEqual(len(self.registro.decisiones(self.a.id)), 1)

    def test_expirada(self):
        self.ms.restricciones[self.sid] = datetime.now(timezone.utc) - timedelta(minutes=1)
        r = self.resolver(self.a.id, "APROBADA")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "EXPIRADA")
        self.assertEqual(self.registro.decisiones(self.a.id), [])

    def test_sin_autenticar(self):
        for headers in ({}, {"Authorization": "Bearer otro"}):
            self.assertEqual(self.resolver(self.a.id, headers=headers).status_code, 401)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "PENDIENTE")

    def test_un_usuario_no_puede_resolver_ni_su_apelacion_ni_la_ajena(self):
        usuario = TestClient(main.app)
        for id_ in (self.a.id,):
            r = usuario.post(f"{BASE}/{id_}/resolucion", json={"decision": "APROBADA", "justificacion": JUST})
            self.assertEqual(r.status_code, 401)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "PENDIENTE")

    def test_dos_resoluciones_concurrentes(self):
        clientes = [TestClient(main.app) for _ in range(8)]
        decisiones = ["APROBADA", "RECHAZADA"] * 4
        with ThreadPoolExecutor(max_workers=8) as pool:
            codigos = list(pool.map(
                lambda par: par[0].post(
                    f"{BASE}/{self.a.id}/resolucion",
                    json={"decision": par[1], "justificacion": JUST}, headers=AUTH,
                ).status_code,
                zip(clientes, decisiones),
            ))
        self.assertEqual(sorted(codigos), [200] + [409] * 7)
        self.assertEqual(len(self.registro.decisiones(self.a.id)), 1)
        self.assertEqual(self.registro.decisiones(self.a.id)[0].decision, self.ap.obtener(self.a.id).estado)

    def test_concurrencia_en_el_almacen(self):
        barrera = threading.Barrier(2)
        resultados = []

        def tarea(operacion):
            barrera.wait()
            try:
                resultados.append(operacion().estado)
            except ApelacionYaResueltaError:
                resultados.append("409")

        hilos = [
            threading.Thread(target=tarea, args=(lambda: self.ap.aprobar(self.a.id, MODERADOR, JUST),)),
            threading.Thread(target=tarea, args=(lambda: self.ap.resolver(self.a.id, "RECHAZADA", MODERADOR, JUST),)),
        ]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
        self.assertEqual(resultados.count("409"), 1)

    def test_aprobar_levanta_solo_la_restriccion_correspondiente(self):
        b, _ = self.crear(sid="sesion-4f-b")
        fin_b = self.ms.restricciones["sesion-4f-b"]
        self.assertEqual(self.resolver(self.a.id, "APROBADA").status_code, 200)
        self.assertIsNone(self.ms.restricciones.get(self.sid))
        self.assertEqual(self.ms.restricciones["sesion-4f-b"], fin_b)
        self.assertEqual(self.ap.obtener(b.id).estado, "PENDIENTE")

    def test_aprobar_conserva_contadores_e_historial(self):
        infr = self.ms.obtener_infracciones(self.sid)
        adv = copy.deepcopy(self.ms.advertencias_vulgaridad)
        hist = copy.deepcopy(self.inc.historial(self.sid))
        self.assertEqual(self.resolver(self.a.id, "APROBADA").status_code, 200)
        self.assertEqual(self.ms.obtener_infracciones(self.sid), infr)
        self.assertEqual(self.ms.advertencias_vulgaridad, adv)
        self.assertEqual(self.inc.historial(self.sid), hist)

    def test_decision_humana_contraria_a_la_ia(self):
        rec = self.recomendar(self.a.id).json()
        self.assertEqual(rec["decision_sugerida"], "RECHAZAR")
        r = self.resolver(self.a.id, "APROBADA", recomendacion_id=rec["recomendacion_id"])
        self.assertEqual(r.status_code, 200, r.text)
        dec = r.json()["decision"]
        self.assertEqual((dec["decision"], dec["decision_sugerida"], dec["coincide_con_ia"]), ("APROBADA", "RECHAZAR", False))
        aud = self.http.get(f"{BASE}/{self.a.id}/auditoria", headers=AUTH).json()
        self.assertEqual(len(aud["recomendaciones_ia"]), 1)
        self.assertEqual(aud["recomendaciones_ia"][0]["decision_sugerida"], "RECHAZAR")
        self.assertEqual(aud["decisiones_humanas"][0]["decision"], "APROBADA")

    def test_decision_coincidente_con_la_ia(self):
        rec = self.recomendar(self.a.id).json()
        dec = self.resolver(self.a.id, "RECHAZADA", recomendacion_id=rec["recomendacion_id"]).json()["decision"]
        self.assertTrue(dec["coincide_con_ia"])

    def test_resolucion_manual_sin_ia(self):
        r = self.resolver(self.a.id, "APROBADA")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.cliente.numero_llamadas, 0)
        self.assertEqual(self.registro.recomendaciones(self.a.id), [])

    def test_identidad_y_justificacion_registradas(self):
        r = self.resolver(self.a.id, "RECHAZADA")
        [d] = self.registro.decisiones(self.a.id)
        self.assertEqual((d.moderador_id, d.justificacion, d.decision, d.origen), (MODERADOR, JUST, "RECHAZADA", "RESOLUCION"))
        self.assertEqual(d.fecha, self.ap.obtener(self.a.id).fecha_resolucion)
        self.assertEqual(r.json()["decision"]["moderador_id"], MODERADOR)

    def test_recomendacion_falsa_o_de_otra_apelacion_se_rechaza(self):
        b, res_b = self.crear(sid="sesion-4f-b")
        self.montar([turno_completo(), final(res_b)])
        rec_b = self.recomendar(b.id).json()["recomendacion_id"]
        for falsa in (rec_b, "00000000-0000-0000-0000-000000000000", "inventada"):
            r = self.resolver(self.a.id, "APROBADA", recomendacion_id=falsa)
            self.assertEqual(r.status_code, 422, falsa)
        self.assertEqual(self.resolver(self.a.id, recomendacion_id=123).status_code, 422)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "PENDIENTE")
        self.assertEqual(self.registro.decisiones(self.a.id), [])

    def test_rutas_antiguas_responden_410_y_no_tocan_nada(self):
        antes = self.foto()
        for accion in ("aprobar", "rechazar"):
            for cuerpo in (None, {}, {"justificacion": JUST}, {"decision": "APROBADA", "justificacion": JUST}):
                r = self.http.post(f"{BASE}/{self.a.id}/{accion}", headers=AUTH, json=cuerpo)
                self.assertEqual(r.status_code, 410, (accion, cuerpo))
                self.assertIn("/resolucion", r.json()["detail"]["ruta_vigente"])
            # Siguen protegidas: sin credenciales, 401 (no revelan nada).
            self.assertEqual(TestClient(main.app).post(f"{BASE}/{self.a.id}/{accion}").status_code, 401)
        self.assertEqual(self.foto(), antes)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "PENDIENTE")
        self.assertEqual(self.registro.decisiones(self.a.id), [])
        rutas = main.app.openapi()["paths"]
        for accion in ("aprobar", "rechazar"):
            self.assertTrue(rutas[f"{BASE}/{{apelacion_id}}/{accion}"]["post"].get("deprecated"), accion)
        self.assertFalse(rutas[f"{BASE}/{{apelacion_id}}/resolucion"]["post"].get("deprecated", False))

    def test_ninguna_ruta_resuelve_con_justificacion_vacia_o_de_espacios(self):
        # Barrido de TODAS las rutas de escritura de la API (OpenAPI), con
        # varios cuerpos sin justificación válida: la apelación no cambia.
        escritura = {"post", "put", "patch", "delete"}
        rutas = [
            (metodo, ruta.replace("{apelacion_id}", self.a.id))
            for ruta, ops in main.app.openapi()["paths"].items()
            for metodo in ops if metodo in escritura
            if ruta.startswith(BASE)
        ]
        self.assertIn(("post", f"{BASE}/{self.a.id}/resolucion"), rutas)
        self.assertIn(("post", f"{BASE}/{self.a.id}/aprobar"), rutas)
        antes = self.foto()
        cuerpos = [None, {}]
        for decision in ("APROBADA", "RECHAZADA"):
            for just in ("", " ", "   \n\t  ", None):
                cuerpos.append({"decision": decision, "justificacion": just})
            cuerpos.append({"decision": decision})
        for metodo, ruta in rutas:
            for cuerpo in cuerpos:
                r = self.http.request(metodo.upper(), ruta, headers=AUTH, json=cuerpo)
                if ruta.endswith(("/resolucion", "/aprobar", "/rechazar")):
                    self.assertIn(r.status_code, (410, 422), (metodo, ruta, cuerpo))
                self.assertEqual(self.ap.obtener(self.a.id).estado, "PENDIENTE", (metodo, ruta, cuerpo))
        self.assertEqual(self.registro.decisiones(self.a.id), [])
        # Las únicas que modifican estados de apelaciones son /resolucion y
        # /recomendacion (esta solo lee la apelación): la foto no cambia.
        foto = self.foto()
        self.assertEqual(foto[0], antes[0])
        self.assertEqual(foto[1], antes[1])
        self.assertEqual(foto[4], antes[4])

    def test_justificacion_vacia_o_de_espacios_con_cookie_y_csrf(self):
        # La validación también aplica con sesión de cookie (y tras pasar CSRF).
        registro = sm.RegistroSesiones()
        for nombre, valor in (("registro_sesiones", registro), ("limitador_login", sm.LimitadorIntentos())):
            q = patch.object(sm, nombre, valor)
            q.start()
            self.addCleanup(q.stop)
        r = self.http.post("/api/moderador/sesion", json={"password": PASSWORD}, headers={"Origin": ORIGEN})
        h = {"Origin": ORIGEN, "X-CSRF-Token": r.json()["csrf_token"]}
        for just in ("", "    "):
            self.assertEqual(self.resolver(self.a.id, "APROBADA", just, headers=h).status_code, 422)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "PENDIENTE")
        ok = self.resolver(self.a.id, "APROBADA", "  Aprobada tras revisar el contexto.  ", headers=h)
        self.assertEqual(ok.status_code, 200, ok.text)
        [d] = self.registro.decisiones(self.a.id)
        self.assertEqual(d.justificacion, "Aprobada tras revisar el contexto.")
        self.assertEqual(self.ap.obtener(self.a.id).justificacion, "Aprobada tras revisar el contexto.")
        self.assertEqual(self.resolver(self.a.id, "RECHAZADA", JUST, headers=h).status_code, 409)
        self.assertEqual(len(self.registro.decisiones(self.a.id)), 1)

    def test_toda_decision_auditada_tiene_justificacion(self):
        b, _ = self.crear(sid="sesion-4f-b")
        self.assertEqual(self.resolver(self.a.id, "APROBADA").status_code, 200)
        self.assertEqual(self.resolver(b.id, "RECHAZADA").status_code, 200)
        for id_ in (self.a.id, b.id):
            self.http.post(f"{BASE}/{id_}/aprobar", headers=AUTH)
            self.http.post(f"{BASE}/{id_}/rechazar", headers=AUTH)
            for d in self.registro.decisiones(id_):
                self.assertTrue(d.justificacion and d.justificacion.strip())
                self.assertEqual(d.origen, "RESOLUCION")
            self.assertEqual(len(self.registro.decisiones(id_)), 1)

    def test_almacen_valida_la_justificacion(self):
        for just in (None, "", "  ", "y" * 1001, 5):
            with self.assertRaises(JustificacionInvalidaError):
                self.ap.aprobar(self.a.id, MODERADOR, just)
            with self.assertRaises(JustificacionInvalidaError):
                self.ap.resolver(self.a.id, "RECHAZADA", MODERADOR, just)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "PENDIENTE")


# ======================================================================
class TestSeguridad(Base):
    def setUp(self):
        super().setUp()
        self.a, self.res = self.crear()
        self.montar([turno_completo(), final(self.res)])
        self.registro_sesiones = sm.RegistroSesiones()
        for nombre, valor in (("registro_sesiones", self.registro_sesiones),
                              ("limitador_login", sm.LimitadorIntentos())):
            q = patch.object(sm, nombre, valor)
            q.start()
            self.addCleanup(q.stop)

    def entrar(self):
        r = self.http.post("/api/moderador/sesion", json={"password": PASSWORD}, headers={"Origin": ORIGEN})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["csrf_token"]

    def test_cookie_exige_csrf_y_origin(self):
        csrf = self.entrar()
        sin_csrf = self.resolver(self.a.id, headers={"Origin": ORIGEN})
        mal_csrf = self.resolver(self.a.id, headers={"Origin": ORIGEN, "X-CSRF-Token": "x" * 43})
        mal_origen = self.resolver(self.a.id, headers={"Origin": "https://malicioso.example", "X-CSRF-Token": csrf})
        rec_sin_csrf = self.recomendar(self.a.id, headers={"Origin": ORIGEN})
        for r in (sin_csrf, mal_csrf, mal_origen, rec_sin_csrf):
            self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "PENDIENTE")
        self.assertEqual(self.cliente.numero_llamadas, 0)
        ok = self.resolver(self.a.id, headers={"Origin": ORIGEN, "X-CSRF-Token": csrf})
        self.assertEqual(ok.status_code, 200, ok.text)

    def test_no_acepta_session_id_ni_campos_arbitrarios(self):
        otra, _ = self.crear(sid="sesion-victima")
        for extra in ({"session_id": "sesion-victima"}, {"moderador_id": "impostor"},
                      {"apelacion_id": otra.id}, {"incidente_id": "x"}):
            r = self.resolver(self.a.id, **extra)
            self.assertEqual(r.status_code, 422, extra)
        r = self.recomendar(self.a.id, json={"session_id": "sesion-victima"})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.ap.obtener(self.a.id).estado, "PENDIENTE")
        self.assertEqual(self.ap.obtener(otra.id).estado, "PENDIENTE")

    def test_las_herramientas_del_agente_no_pueden_modificar_apelaciones(self):
        self.assertEqual(NOMBRES_PERMITIDOS, frozenset({
            "obtener_apelacion", "obtener_incidente", "obtener_clasificacion_original",
            "obtener_historial_sesion", "reevaluar_comentario", "consultar_politica_sancion",
        }))
        # El modelo pide una "herramienta" de resolución: se rechaza y nada cambia.
        b, res_b = self.crear(sid="sesion-4f-b")
        self.montar([
            respuesta_con_herramientas(("resolver_apelacion", {"decision": "APROBADA"}),
                                       ("aprobar", {})),
            turno_completo(), final(res_b, rec="APROBAR"),
        ])
        antes = self.foto()
        r = self.recomendar(b.id)
        self.assertIn(r.status_code, (200, 502))
        self.assertEqual(self.foto(), antes)
        self.assertEqual(self.ap.obtener(b.id).estado, "PENDIENTE")

    def test_guarda_estatica_la_recomendacion_no_escribe(self):
        prohibidos = {"aprobar", "resolver", "levantar_restriccion", "levantar_restriccion_si",
                      "registrar_infraccion", "aplicar_restriccion", "crear", "registrar_decision"}
        arbol = ast.parse((RAIZ / "api" / "rutas_resolucion.py").read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.FunctionDef) and nodo.name in ("recomendar_resolucion", "consultar_recomendacion"):
                usados = {n.attr for n in ast.walk(nodo) if isinstance(n, ast.Attribute)}
                self.assertFalse(usados & prohibidos, (nodo.name, usados & prohibidos))
        # El agente no conoce la ruta de resolución ni el registro de auditoría.
        for modulo in ("agente_apelaciones.py", "herramientas.py", "fuente_apelacion.py", "prompts.py"):
            fuente = (RAIZ / "api" / "agente" / modulo).read_text(encoding="utf-8")
            for termino in ("/resolucion", "auditoria_apelaciones", "rutas_resolucion", "registrar_decision"):
                self.assertNotIn(termino, fuente.lower(), (modulo, termino))

    def test_sin_secretos_en_respuestas_ni_logs(self):
        with self.assertLogs(level="DEBUG") as logs:
            csrf = self.entrar()
            h = {"Origin": ORIGEN, "X-CSRF-Token": csrf}
            rec = self.recomendar(self.a.id, headers=h)
            res = self.resolver(self.a.id, "APROBADA", headers=h, recomendacion_id=rec.json()["recomendacion_id"])
            aud = self.http.get(f"{BASE}/{self.a.id}/auditoria", headers=h)
            import logging
            logging.getLogger("prueba").info("fin")
        salida = "\n".join(logs.output) + rec.text + res.text + aud.text
        for secreto in (TOKEN, PASSWORD, SECRETO, csrf, self.a.session_id):
            self.assertNotIn(secreto, salida)
        self.assertNotIn("session_id", rec.text + res.text + aud.text)
        self.assertNotIn(JUST, "\n".join(logs.output))  # la justificación no va a los logs

    def test_las_rutas_nuevas_exigen_moderador(self):
        nuevas = [("POST", "recomendacion"), ("GET", "recomendacion"), ("POST", "resolucion"), ("GET", "auditoria")]
        usuario = TestClient(main.app)
        for metodo, sufijo in nuevas:
            r = usuario.request(metodo, f"{BASE}/{self.a.id}/{sufijo}", json={"decision": "APROBADA", "justificacion": JUST})
            self.assertEqual(r.status_code, 401, (metodo, sufijo))


if __name__ == "__main__":
    unittest.main()
