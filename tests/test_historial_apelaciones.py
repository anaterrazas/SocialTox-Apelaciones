"""Historial terminal de apelaciones (APROBADA, RECHAZADA, EXPIRADA) y
relación entre un análisis sancionado y su apelación.

Sin red ni modelo real: stores en memoria, una app mínima con las rutas de
apelaciones y, para /api/analizar, api.main con el clasificador sustituido
por un stub (mismo mecanismo que tests/test_integracion_main.py).
"""

import os
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

import tests.test_integracion_main as _integracion
from api.apelaciones_store import (
    APROBADA,
    EXPIRACION_NO_VIGENTE,
    EXPIRACION_REEMPLAZADA,
    EXPIRACION_VENCIDA,
    EXPIRADA,
    MAX_RESUELTAS_LISTADO,
    PENDIENTE,
    RECHAZADA,
    ApelacionesStore,
    ApelacionExpiradaError,
)
from api.auditoria_apelaciones import RegistroAuditoria
from api.incidentes_store import IncidentesStore
from api.moderation_store import ModerationStore
from api.rutas_apelaciones import (
    obtener_apelaciones_store,
    obtener_incidentes_store,
    obtener_registro_auditoria,
    router_moderador,
    router_usuario,
)
from api.rutas_resolucion import router_resolucion

TOKEN = "tok-historial-" + "h" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ENV = {"SOCIALTOX_MODERATOR_TOKEN": TOKEN, "SOCIALTOX_MODERATOR_ID": "mod-historial"}
JUSTIFICACION = "Decisión del moderador tras revisar el caso."
RUTA_MOD = "/api/moderador/apelaciones"


def setUpModule():
    _integracion.setUpModule()


def tearDownModule():
    _integracion.tearDownModule()


class Base(unittest.TestCase):
    def setUp(self):
        self.ms = ModerationStore()
        self.inc = IncidentesStore()
        self.ap = ApelacionesStore(self.ms, self.inc)

    def restringir(self, sid, n=2, minutos=5):
        fin = self.ms.aplicar_restriccion(sid, minutos)
        return self.inc.registrar(
            sid,
            {"comentario": "c", "categoria_predicha": "OFG", "probabilidades": {"OFG": 0.9}, "margen": 0.5},
            {"infracciones": n, "estado": "RESTRINGIDO", "duracion_minutos": minutos,
             "fecha_fin": fin.isoformat(), "tipo_infraccion": "DIRECTA"},
        )

    def pendiente(self, sid, minutos=5):
        return self.ap.crear(sid, self.restringir(sid, minutos=minutos).id, "motivo")

    def aprobada(self, sid):
        return self.ap.aprobar(self.pendiente(sid).id, "mod-1", JUSTIFICACION)

    def rechazada(self, sid):
        return self.ap.resolver(self.pendiente(sid).id, RECHAZADA, "mod-1", JUSTIFICACION)

    def expirada_levantada(self, sid):
        a = self.pendiente(sid)
        self.ms.levantar_restriccion(sid)  # deja de estar vigente sin decisión
        return self.ap.obtener(a.id)


# ====================================================================== store
class TestHistorialStore(Base):
    def test_1_2_3_incluye_aprobadas_rechazadas_y_expiradas(self):
        ap, re, ex = self.aprobada("s-ap"), self.rechazada("s-re"), self.expirada_levantada("s-ex")
        historial = {a.id: a for a in self.ap.listar_historial()}
        self.assertEqual(set(historial), {ap.id, re.id, ex.id})
        self.assertEqual(historial[ap.id].estado, APROBADA)
        self.assertEqual(historial[re.id].estado, RECHAZADA)
        self.assertEqual(historial[ex.id].estado, EXPIRADA)

    def test_4_excluye_pendientes(self):
        pend = self.pendiente("s-pend")
        self.aprobada("s-ap")
        self.assertNotIn(pend.id, {a.id for a in self.ap.listar_historial()})
        self.assertEqual([a.id for a in self.ap.listar_pendientes()], [pend.id])

    def test_la_lista_de_decisiones_humanas_se_mantiene_separada(self):
        ap, re, ex = self.aprobada("s-ap"), self.rechazada("s-re"), self.expirada_levantada("s-ex")
        self.assertEqual({a.id for a in self.ap.listar_resueltas()}, {ap.id, re.id})
        self.assertIn(ex.id, {a.id for a in self.ap.listar_historial()})

    def test_la_expiracion_perezosa_se_aplica_al_listar(self):
        a = self.pendiente("s1")
        self.ms.levantar_restriccion("s1")  # sin consultar la apelación antes
        historial = self.ap.listar_historial()
        self.assertEqual([x.id for x in historial], [a.id])
        self.assertEqual(historial[0].estado, EXPIRADA)

    def test_6_expirada_sin_moderador_ni_justificacion(self):
        e = self.expirada_levantada("s1")
        self.assertIsNone(e.moderador_id)
        self.assertIsNone(e.justificacion)
        self.assertIsNotNone(e.fecha_resolucion)  # cuándo se registró la expiración

    def test_motivo_no_vigente_sin_fecha_inventada(self):
        e = self.expirada_levantada("s1")
        self.assertEqual(e.motivo_expiracion, EXPIRACION_NO_VIGENTE)
        self.assertIsNone(e.fecha_expiracion)

    def test_motivo_vencida_con_la_fecha_fin_de_la_sancion(self):
        a = self.pendiente("s1", minutos=0.005)  # 0,3 s
        incidente = self.inc.ultimo_restringido("s1")
        time.sleep(0.5)
        e = self.ap.obtener(a.id)
        self.assertEqual(e.estado, EXPIRADA)
        self.assertEqual(e.motivo_expiracion, EXPIRACION_VENCIDA)
        self.assertEqual(e.fecha_expiracion, incidente.fecha_fin_restriccion)
        self.assertLessEqual(e.fecha_expiracion, e.fecha_resolucion)

    def test_motivo_reemplazada_con_la_fecha_de_la_sancion_posterior(self):
        a = self.pendiente("s1")
        nueva = self.restringir("s1", n=3, minutos=15)
        e = self.ap.obtener(a.id)
        self.assertEqual(e.estado, EXPIRADA)
        self.assertEqual(e.motivo_expiracion, EXPIRACION_REEMPLAZADA)
        self.assertEqual(e.fecha_expiracion, nueva.fecha_utc)
        # La sanción posterior sigue vigente: consultar no la toca.
        self.assertEqual(self.ms.obtener_restriccion("s1"), nueva.fecha_fin_restriccion)

    def test_aprobar_tarde_registra_la_causa(self):
        a = self.pendiente("s1")
        self.restringir("s1", n=3, minutos=15)
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.aprobar(a.id, "mod-1", JUSTIFICACION)
        e = self.ap.obtener(a.id)
        self.assertEqual((e.estado, e.motivo_expiracion, e.moderador_id), (EXPIRADA, EXPIRACION_REEMPLAZADA, None))

    def test_resueltas_no_tienen_datos_de_expiracion(self):
        for a in (self.aprobada("s-ap"), self.rechazada("s-re")):
            self.assertIsNone(a.motivo_expiracion)
            self.assertIsNone(a.fecha_expiracion)

    def test_expirada_no_se_aprueba_ni_rechaza_ni_vuelve_a_pendiente(self):
        e = self.expirada_levantada("s1")
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.aprobar(e.id, "mod-1", JUSTIFICACION)
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.resolver(e.id, RECHAZADA, "mod-1", JUSTIFICACION)
        # Una restricción nueva de la misma sesión no la reactiva.
        self.restringir("s1", n=3)
        for _ in range(2):
            self.ap.listar_historial()
            self.ap.listar_pendientes()
        actual = self.ap.obtener(e.id)
        self.assertEqual(actual.estado, EXPIRADA)
        self.assertEqual(actual, e)  # ni fecha ni motivo cambian al reconsultar

    def test_consultar_el_historial_no_toca_sanciones_ni_contadores(self):
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_infraccion("s1")
        a = self.pendiente("s1")
        fin = self.ms.obtener_restriccion("s1")
        incidentes = self.inc.historial("s1")
        for _ in range(3):
            self.ap.listar_historial()
        self.assertEqual(self.ms.obtener_restriccion("s1"), fin)
        self.assertEqual(self.ms.obtener_infracciones("s1"), 2)
        self.assertEqual(self.inc.historial("s1"), incidentes)
        self.assertEqual(self.ap.obtener(a.id).estado, PENDIENTE)

    def test_orden_y_limite(self):
        ids = [self.rechazada(f"s-{i}").id for i in range(3)]
        self.assertEqual([a.id for a in self.ap.listar_historial()], list(reversed(ids)))
        self.assertEqual(len(self.ap.listar_historial(limite=2)), 2)
        self.assertLessEqual(len(self.ap.listar_historial(limite=10_000)), MAX_RESUELTAS_LISTADO)


# ====================================================================== rutas
class BaseRutas(Base):
    def setUp(self):
        super().setUp()
        p = patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        app = FastAPI()
        app.add_middleware(SessionMiddleware, secret_key="secreto-de-prueba")
        app.include_router(router_usuario)
        app.include_router(router_moderador)
        app.include_router(router_resolucion)
        registro = RegistroAuditoria()
        app.dependency_overrides[obtener_apelaciones_store] = lambda: self.ap
        app.dependency_overrides[obtener_incidentes_store] = lambda: self.inc
        app.dependency_overrides[obtener_registro_auditoria] = lambda: registro

        @app.get("/test/sesion")
        def sesion(request: Request):
            request.session.setdefault("session_id", str(uuid4()))
            return {"session_id": request.session["session_id"]}

        self.app = app
        self.moderador = TestClient(app)

    def usuario(self):
        cliente = TestClient(self.app)
        return cliente, cliente.get("/test/sesion").json()["session_id"]

    def apelar(self, cliente, sid):
        self.restringir(sid)
        r = cliente.post("/api/apelaciones", json={"motivo": "fue un error"})
        self.assertEqual(r.status_code, 201)
        return r.json()["id"]

    def resolver(self, id_, decision):
        r = self.moderador.post(
            f"{RUTA_MOD}/{id_}/resolucion", headers=AUTH,
            json={"decision": decision, "justificacion": JUSTIFICACION},
        )
        self.assertEqual(r.status_code, 200, r.text)


class TestHistorialRutas(BaseRutas):
    def escenario(self):
        (u1, s1), (u2, s2), (u3, s3), (u4, s4) = (self.usuario() for _ in range(4))
        ap, re, ex, pend = (self.apelar(u, s) for u, s in ((u1, s1), (u2, s2), (u3, s3), (u4, s4)))
        self.resolver(ap, "APROBADA")
        self.resolver(re, "RECHAZADA")
        self.ms.levantar_restriccion(s3)
        return {"ap": ap, "re": re, "ex": ex, "pend": pend, "u3": u3, "u1": u1}

    def test_historial_exige_autorizacion(self):
        self.assertEqual(self.moderador.get(RUTA_MOD, params={"estado": "historial"}).status_code, 401)

    def test_historial_del_moderador_con_los_tres_estados(self):
        e = self.escenario()
        r = self.moderador.get(RUTA_MOD, params={"estado": "historial"}, headers=AUTH)
        self.assertEqual(r.status_code, 200)
        por_id = {a["id"]: a for a in r.json()}
        self.assertEqual(set(por_id), {e["ap"], e["re"], e["ex"]})  # sin la PENDIENTE
        self.assertEqual(por_id[e["ap"]]["estado"], "APROBADA")
        self.assertEqual(por_id[e["ap"]]["moderador_id"], "mod-historial")
        self.assertEqual(por_id[e["re"]]["estado"], "RECHAZADA")
        self.assertEqual(por_id[e["re"]]["justificacion"], JUSTIFICACION)
        expirada = por_id[e["ex"]]
        self.assertEqual(expirada["estado"], "EXPIRADA")
        self.assertIsNone(expirada["moderador_id"])
        self.assertIsNone(expirada["justificacion"])
        self.assertEqual(expirada["motivo_expiracion"], EXPIRACION_NO_VIGENTE)
        self.assertIsNone(expirada["fecha_expiracion"])  # no se inventa
        for a in r.json():
            self.assertNotIn("session_id", a)
            if a["estado"] != "EXPIRADA":
                self.assertIsNone(a["motivo_expiracion"])
                self.assertIsNone(a["fecha_expiracion"])

    def test_resueltas_sigue_siendo_solo_decisiones_humanas(self):
        e = self.escenario()
        r = self.moderador.get(RUTA_MOD, params={"estado": "resueltas"}, headers=AUTH)
        self.assertEqual({a["id"] for a in r.json()}, {e["ap"], e["re"]})
        pend = self.moderador.get(RUTA_MOD, headers=AUTH)
        self.assertEqual([a["id"] for a in pend.json()], [e["pend"]])

    def test_estado_desconocido_se_rechaza(self):
        r = self.moderador.get(RUTA_MOD, params={"estado": "EXPIRADA"}, headers=AUTH)
        self.assertEqual(r.status_code, 422)

    def test_detalle_de_una_expirada(self):
        e = self.escenario()
        d = self.moderador.get(f"{RUTA_MOD}/{e['ex']}", headers=AUTH).json()
        self.assertEqual(d["estado"], "EXPIRADA")
        self.assertIsNone(d["moderador_id"])
        self.assertIn("motivo_expiracion", d)

    def test_expirada_no_se_resuelve_por_la_api(self):
        e = self.escenario()
        for decision in ("APROBADA", "RECHAZADA"):
            r = self.moderador.post(
                f"{RUTA_MOD}/{e['ex']}/resolucion", headers=AUTH,
                json={"decision": decision, "justificacion": JUSTIFICACION},
            )
            self.assertEqual(r.status_code, 409)
        self.assertEqual(self.ap.obtener(e["ex"]).estado, EXPIRADA)

    def test_5_el_usuario_ve_su_expirada_y_solo_las_suyas(self):
        e = self.escenario()
        propias = e["u3"].get("/api/apelaciones").json()
        self.assertEqual([a["id"] for a in propias], [e["ex"]])
        self.assertEqual(propias[0]["estado"], "EXPIRADA")
        self.assertEqual(propias[0]["motivo_expiracion"], EXPIRACION_NO_VIGENTE)
        self.assertNotIn("moderador_id", propias[0])
        self.assertNotIn("session_id", propias[0])
        # Aislamiento: otra sesión no la lista ni puede consultarla.
        ajenas = e["u1"].get("/api/apelaciones").json()
        self.assertNotIn(e["ex"], {a["id"] for a in ajenas})
        self.assertEqual(e["u1"].get(f"/api/apelaciones/{e['ex']}").status_code, 404)
        self.assertEqual(TestClient(self.app).get("/api/apelaciones").json(), [])


# ============================================== análisis <-> apelación (main real)
class TestAnalisisYApelacion(unittest.TestCase):
    def setUp(self):
        p = patch.dict(os.environ, _integracion.ENV)
        p.start()
        self.addCleanup(p.stop)
        self.main = _integracion.main
        self.usuario = TestClient(self.main.app)

    def analizar(self, cliente, texto):
        with patch.object(self.main, "analizar_comentario", side_effect=_integracion.resultado_ofensivo):
            return cliente.post("/api/analizar", json={"comentario": texto})

    def test_7_8_solo_el_analisis_sancionado_trae_incidente_y_coincide_con_la_apelacion(self):
        advertencia = self.analizar(self.usuario, "uno").json()
        self.assertEqual(advertencia["moderacion"]["estado"], "ADVERTENCIA")
        self.assertIsNone(advertencia["incidente_id"])  # sin sanción: nada que apelar

        sancion = self.analizar(self.usuario, "dos").json()
        self.assertEqual(sancion["moderacion"]["estado"], "RESTRINGIDO")
        incidente_id = sancion["incidente_id"]
        self.assertIsInstance(incidente_id, str)

        # 8: antes de apelar no hay apelación asociada a ese incidente.
        self.assertEqual(self.usuario.get("/api/apelaciones").json(), [])

        creada = self.usuario.post("/api/apelaciones", json={"motivo": "era una cita"}).json()
        self.assertEqual(creada["incidente_id"], incidente_id)
        propias = self.usuario.get("/api/apelaciones").json()
        self.assertEqual([(a["id"], a["incidente_id"]) for a in propias], [(creada["id"], incidente_id)])

        # Otra sesión no ve esa apelación ni puede relacionarla.
        otro = TestClient(self.main.app)
        self.assertEqual(otro.get("/api/apelaciones").json(), [])

    def test_10_consultar_no_duplica_ni_altera_sanciones(self):
        self.analizar(self.usuario, "uno")
        incidente_id = self.analizar(self.usuario, "dos").json()["incidente_id"]
        self.usuario.post("/api/apelaciones", json={"motivo": "era una cita"})
        sesion_antes = self.usuario.get("/api/sesion").json()
        for _ in range(3):
            lista = self.usuario.get("/api/apelaciones").json()
        self.assertEqual(len(lista), 1)  # una apelación, sin duplicados
        self.assertEqual(lista[0]["incidente_id"], incidente_id)
        sesion_despues = self.usuario.get("/api/sesion").json()
        for clave in ("estado", "infracciones", "fecha_fin"):
            self.assertEqual(sesion_antes.get(clave), sesion_despues.get(clave))


if __name__ == "__main__":
    unittest.main()
