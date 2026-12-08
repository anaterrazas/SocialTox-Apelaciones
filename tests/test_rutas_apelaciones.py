"""Pruebas de rutas y autorización con una app mínima (sin cargar el modelo)."""

import logging
import os
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from api.apelaciones_store import ApelacionesStore
from api.incidentes_store import IncidentesStore
from api.moderation_store import ModerationStore
from api.auditoria_apelaciones import RegistroAuditoria
from api.rutas_apelaciones import (
    obtener_apelaciones_store,
    obtener_incidentes_store,
    obtener_registro_auditoria,
    router_moderador,
    router_usuario,
)
from api.rutas_resolucion import router_resolucion

# Etapa 4F: se resuelve solo en POST .../resolucion, con justificación.
JUSTIFICACION = "Decisión del moderador tras revisar el caso."

TOKEN = "tok-" + "abcdefghij" * 4  # 44 caracteres
MODERADOR = "mod-servidor"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ENV = {
    "SOCIALTOX_MODERATOR_TOKEN": TOKEN,
    "SOCIALTOX_MODERATOR_ID": MODERADOR,
}


class Base(unittest.TestCase):
    def setUp(self):
        self.parche = patch.dict(os.environ, ENV)
        self.parche.start()
        self.addCleanup(self.parche.stop)

        self.ms = ModerationStore()
        self.inc = IncidentesStore()
        self.ap = ApelacionesStore(self.ms, self.inc)

        app = FastAPI()
        app.add_middleware(SessionMiddleware, secret_key="secreto-de-prueba")
        app.include_router(router_usuario)
        app.include_router(router_moderador)
        app.include_router(router_resolucion)
        self.registro = RegistroAuditoria()
        app.dependency_overrides[obtener_apelaciones_store] = lambda: self.ap
        app.dependency_overrides[obtener_incidentes_store] = lambda: self.inc
        app.dependency_overrides[obtener_registro_auditoria] = lambda: self.registro

        @app.get("/test/sesion")
        def sesion(request: Request):  # equivale a obtener_session_id de main
            request.session.setdefault("session_id", str(uuid4()))
            return {"session_id": request.session["session_id"]}

        self.app = app
        self.usuario = TestClient(app)
        self.sid = self.usuario.get("/test/sesion").json()["session_id"]
        self.moderador = TestClient(app)  # sin cookie de usuario

    def restringir(self, sid, n=2, minutos=5, comentario="comentario"):
        fin = self.ms.aplicar_restriccion(sid, minutos)
        return self.inc.registrar(
            sid,
            {
                "comentario": comentario,
                "categoria_predicha": "OFG",
                "probabilidades": {"OFG": 0.9, "NO": 0.1},
                "margen": 0.5,
            },
            {
                "infracciones": n,
                "estado": "RESTRINGIDO",
                "duracion_minutos": minutos,
                "fecha_fin": fin.isoformat(),
                "tipo_infraccion": "DIRECTA",
            },
        ).id

    def apelar(self, motivo="fue un error", client=None):
        return (client or self.usuario).post(
            "/api/apelaciones", json={"motivo": motivo}
        )

    def crear_pendiente(self):
        self.restringir(self.sid)
        r = self.apelar()
        self.assertEqual(r.status_code, 201)
        return r.json()["id"]

    def resolver(self, id_, decision, json=None, **kw):
        cuerpo = {"decision": decision, "justificacion": JUSTIFICACION, **(json or {})}
        return self.moderador.post(
            f"/api/moderador/apelaciones/{id_}/resolucion", headers=AUTH, json=cuerpo, **kw
        )

    def aprobar(self, id_, **kw):
        return self.resolver(id_, "APROBADA", **kw)

    def rechazar(self, id_, **kw):
        return self.resolver(id_, "RECHAZADA", **kw)


class TestAutorizacion(Base):
    RUTA = "/api/moderador/apelaciones"

    def test_token_ausente(self):
        self.assertEqual(self.moderador.get(self.RUTA).status_code, 401)

    def test_token_incorrecto(self):
        r = self.moderador.get(
            self.RUTA, headers={"Authorization": "Bearer " + "x" * 44}
        )
        self.assertEqual(r.status_code, 401)

    def test_esquema_distinto(self):
        for valor in (f"Basic {TOKEN}", TOKEN, "Bearer", "Bearer   "):
            r = self.moderador.get(self.RUTA, headers={"Authorization": valor})
            self.assertEqual(r.status_code, 401, valor)

    def test_token_correcto(self):
        r = self.moderador.get(self.RUTA, headers=AUTH)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), [])

    def test_token_no_ascii_en_la_peticion(self):
        r = self.moderador.get(
            self.RUTA,
            headers={"Authorization": "Bearer ñandú-€".encode("utf-8")},
        )
        self.assertEqual(r.status_code, 401)

    def test_token_configurado_no_ascii(self):
        token = "ñandú-" + "é" * 30
        with patch.dict(os.environ, {"SOCIALTOX_MODERATOR_TOKEN": token}):
            ok = self.moderador.get(
                self.RUTA,
                headers={"Authorization": f"Bearer {token}".encode("utf-8")},
            )
            mal = self.moderador.get(
                self.RUTA,
                headers={"Authorization": "Bearer ñandú".encode("utf-8")},
            )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(mal.status_code, 401)

    def test_configuracion_invalida_da_503(self):
        invalidos = [
            {"SOCIALTOX_MODERATOR_TOKEN": ""},
            {"SOCIALTOX_MODERATOR_TOKEN": "   "},
            {"SOCIALTOX_MODERATOR_TOKEN": "cambia-este-token-del-moderador"},
            {"SOCIALTOX_MODERATOR_TOKEN": "a" * 31},
            {"SOCIALTOX_MODERATOR_ID": ""},
        ]
        for cambio in invalidos:
            with patch.dict(os.environ, cambio):
                r = self.moderador.get(self.RUTA, headers=AUTH)
                self.assertEqual(r.status_code, 503, cambio)
                self.assertNotIn(TOKEN, r.text)
                # Tampoco entra con un token que "coincide" con el valor débil.
                debil = cambio.get("SOCIALTOX_MODERATOR_TOKEN")
                if debil:
                    r = self.moderador.get(
                        self.RUTA, headers={"Authorization": f"Bearer {debil}"}
                    )
                    self.assertEqual(r.status_code, 503)

    def test_configuracion_ausente_da_503(self):
        for var in ("SOCIALTOX_MODERATOR_TOKEN", "SOCIALTOX_MODERATOR_ID"):
            with patch.dict(os.environ):
                os.environ.pop(var)
                r = self.moderador.get(self.RUTA, headers=AUTH)
                self.assertEqual(r.status_code, 503, var)
                r = self.moderador.post(
                    f"{self.RUTA}/x/aprobar", headers=AUTH
                )
                self.assertEqual(r.status_code, 503, var)

    def test_cookie_de_usuario_no_autoriza(self):
        self.restringir(self.sid)
        self.apelar()
        for ruta in (self.RUTA, f"{self.RUTA}/algo"):
            self.assertEqual(self.usuario.get(ruta).status_code, 401)
        self.assertEqual(
            self.usuario.post(f"{self.RUTA}/algo/aprobar").status_code, 401
        )
        self.assertEqual(
            self.usuario.post(f"{self.RUTA}/algo/rechazar").status_code, 401
        )

    def test_token_no_aparece_en_respuestas_ni_logs(self):
        registros = []

        class Captura(logging.Handler):
            def emit(self, record):
                registros.append(record.getMessage())

        raiz = logging.getLogger()
        handler = Captura(level=logging.DEBUG)
        nivel = raiz.level
        raiz.addHandler(handler)
        raiz.setLevel(logging.DEBUG)
        try:
            textos = []
            for headers in (None, {"Authorization": "Bearer " + "z" * 44}, AUTH):
                r = self.moderador.get(self.RUTA, headers=headers)
                textos.append(r.text + str(dict(r.headers)))
            with patch.dict(os.environ, {"SOCIALTOX_MODERATOR_TOKEN": ""}):
                r = self.moderador.get(self.RUTA, headers=AUTH)
                textos.append(r.text + str(dict(r.headers)))
        finally:
            raiz.removeHandler(handler)
            raiz.setLevel(nivel)
        todo = "\n".join(textos + registros)
        self.assertNotIn(TOKEN, todo)

    def test_moderador_id_del_cliente_se_ignora(self):
        id_ = self.crear_pendiente()
        # En el cuerpo se rechaza (campos extra prohibidos) y nada cambia.
        r = self.rechazar(
            id_,
            json={"moderador_id": "intruso"},
        )
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.ap.obtener(id_).estado, "PENDIENTE")
        r = self.rechazar(id_)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["apelacion"]["moderador_id"], MODERADOR)
        # Por query y cabecera se ignora.
        id2 = self.nueva_pendiente_en("otra")
        r = self.moderador.post(
            f"/api/moderador/apelaciones/{id2}/resolucion?moderador_id=intruso",
            headers={**AUTH, "X-Moderador-Id": "intruso"},
            json={"decision": "APROBADA", "justificacion": JUSTIFICACION},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["apelacion"]["moderador_id"], MODERADOR)
        self.assertEqual(r.json()["decision"]["moderador_id"], MODERADOR)

    def nueva_pendiente_en(self, etiqueta):
        cliente = TestClient(self.app)
        sid = cliente.get("/test/sesion").json()["session_id"]
        self.restringir(sid)
        r = self.apelar(client=cliente)
        self.assertEqual(r.status_code, 201)
        return r.json()["id"]


class TestUsuario(Base):
    def test_crear_apelacion(self):
        self.restringir(self.sid)
        r = self.apelar("  mi motivo  ")
        self.assertEqual(r.status_code, 201)
        cuerpo = r.json()
        self.assertEqual(cuerpo["estado"], "PENDIENTE")
        self.assertEqual(cuerpo["motivo"], "mi motivo")
        self.assertNotIn("moderador_id", cuerpo)
        self.assertNotIn("session_id", cuerpo)
        self.assertIsNone(cuerpo["fecha_resolucion"])

    def test_sin_restriccion(self):
        self.assertEqual(self.apelar().status_code, 409)

    def test_sin_sesion(self):
        self.assertEqual(self.apelar(client=TestClient(self.app)).status_code, 409)

    def test_restriccion_vencida(self):
        self.restringir(self.sid, minutos=-1)
        self.assertEqual(self.apelar().status_code, 409)

    def test_duplicada(self):
        self.restringir(self.sid)
        self.assertEqual(self.apelar().status_code, 201)
        self.assertEqual(self.apelar().status_code, 409)

    def test_rechazada_no_se_repite_y_restriccion_posterior_si(self):
        self.restringir(self.sid, minutos=5)
        id1 = self.apelar().json()["id"]
        self.assertEqual(self.rechazar(id1).status_code, 200)
        self.assertEqual(self.apelar().status_code, 409)
        self.restringir(self.sid, n=3, minutos=15)
        self.assertEqual(self.apelar().status_code, 201)

    def test_motivo_invalido(self):
        self.restringir(self.sid)
        for cuerpo in ({"motivo": ""}, {"motivo": "   "}, {"motivo": "x" * 1001}, {}):
            r = self.usuario.post("/api/apelaciones", json=cuerpo)
            self.assertEqual(r.status_code, 422, cuerpo)
        self.assertEqual(self.ap.historial(self.sid), [])

    def test_limite_alcanzado(self):
        for i in range(50):
            self.restringir(self.sid, n=i + 2, minutos=5 + i)
            self.assertEqual(self.apelar().status_code, 201, i)
        self.restringir(self.sid, n=60, minutos=200)
        self.assertEqual(self.apelar().status_code, 429)

    def test_ids_manipulados_se_ignoran(self):
        otro = TestClient(self.app)
        sid_otro = otro.get("/test/sesion").json()["session_id"]
        inc_otro = self.restringir(sid_otro)
        inc_propio = self.restringir(self.sid, minutos=7)
        r = self.usuario.post(
            "/api/apelaciones",
            json={
                "motivo": "m",
                "session_id": sid_otro,
                "incidente_id": inc_otro,
            },
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["incidente_id"], inc_propio)
        self.assertEqual(len(self.ap.historial(self.sid)), 1)
        self.assertEqual(self.ap.historial(sid_otro), [])

    def test_sin_restriccion_propia_no_se_puede_usar_ajena(self):
        otro = TestClient(self.app)
        sid_otro = otro.get("/test/sesion").json()["session_id"]
        self.restringir(sid_otro)
        r = self.usuario.post(
            "/api/apelaciones", json={"motivo": "m", "session_id": sid_otro}
        )
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.ap.historial(sid_otro), [])

    def test_consultar_y_aislamiento(self):
        id_ = self.crear_pendiente()
        r = self.usuario.get(f"/api/apelaciones/{id_}")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("moderador_id", r.json())

        otro = TestClient(self.app)
        otro.get("/test/sesion")
        self.assertEqual(otro.get(f"/api/apelaciones/{id_}").status_code, 404)
        self.assertEqual(
            TestClient(self.app).get(f"/api/apelaciones/{id_}").status_code, 404
        )
        self.assertEqual(
            self.usuario.get("/api/apelaciones/no-existe").status_code, 404
        )

    def test_historial_aislado(self):
        id_ = self.crear_pendiente()
        otro = TestClient(self.app)
        otro.get("/test/sesion")
        self.assertEqual([a["id"] for a in self.usuario.get("/api/apelaciones").json()], [id_])
        self.assertEqual(otro.get("/api/apelaciones").json(), [])
        self.assertEqual(TestClient(self.app).get("/api/apelaciones").json(), [])

    def test_usuario_ve_la_justificacion_pero_no_el_moderador(self):
        # Antes de esta etapa el DTO del usuario NO incluía la justificación;
        # ahora la muestra (texto exacto registrado), sin identificar al moderador.
        id_ = self.crear_pendiente()
        self.rechazar(id_)
        cuerpo = self.usuario.get(f"/api/apelaciones/{id_}").json()
        self.assertEqual(cuerpo["estado"], "RECHAZADA")
        self.assertEqual(cuerpo["justificacion"], JUSTIFICACION)
        self.assertNotIn("moderador_id", cuerpo)
        self.assertNotIn("session_id", cuerpo)


class TestModerador(Base):
    def test_listar_pendientes_y_excluir_expiradas(self):
        id1 = self.crear_pendiente()
        otro = TestClient(self.app)
        sid2 = otro.get("/test/sesion").json()["session_id"]
        self.restringir(sid2)
        id2 = self.apelar(client=otro).json()["id"]
        self.ms.levantar_restriccion(sid2)  # la segunda expira
        r = self.moderador.get("/api/moderador/apelaciones", headers=AUTH)
        self.assertEqual([a["id"] for a in r.json()], [id1])
        self.assertNotIn(id2, [a["id"] for a in r.json()])

    def test_detalle_con_contexto(self):
        self.restringir(self.sid, comentario="texto ofensivo")
        id_ = self.apelar("no era ofensivo").json()["id"]
        r = self.moderador.get(f"/api/moderador/apelaciones/{id_}", headers=AUTH)
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["motivo"], "no era ofensivo")
        self.assertEqual(d["estado"], "PENDIENTE")
        self.assertIsNotNone(d["fecha_creacion"])
        self.assertTrue(d["incidente"]["disponible"])
        self.assertEqual(d["incidente"]["comentario"], "texto ofensivo")
        self.assertEqual(d["incidente"]["categoria"], "OFG")
        self.assertEqual(d["incidente"]["probabilidades"]["OFG"], 0.9)

    def test_detalle_incidente_ya_no_disponible(self):
        id_ = self.crear_pendiente()
        for i in range(50):  # desplaza el incidente fuera del historial
            self.inc.registrar(
                self.sid,
                {"comentario": "c", "categoria_predicha": "OFG",
                 "probabilidades": {"OFG": 0.9}, "margen": 0.5},
                {"infracciones": 1, "estado": "ADVERTENCIA",
                 "tipo_infraccion": "DIRECTA"},
            )
        r = self.moderador.get(f"/api/moderador/apelaciones/{id_}", headers=AUTH)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["incidente"]["disponible"])

    def test_detalle_inexistente(self):
        r = self.moderador.get("/api/moderador/apelaciones/nada", headers=AUTH)
        self.assertEqual(r.status_code, 404)

    def test_rechazar_no_toca_restriccion_ni_contadores(self):
        self.ms.registrar_infraccion(self.sid)
        self.ms.registrar_advertencia_vulgaridad(self.sid)
        id_ = self.crear_pendiente()
        fin = self.ms.obtener_restriccion(self.sid)
        r = self.rechazar(id_)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["apelacion"]["estado"], "RECHAZADA")
        self.assertEqual(r.json()["apelacion"]["moderador_id"], MODERADOR)
        self.assertEqual(self.ms.obtener_restriccion(self.sid), fin)
        self.assertEqual(self.ms.obtener_infracciones(self.sid), 1)
        self.assertEqual(self.ms.obtener_advertencias_vulgaridad(self.sid), 1)

    def test_aprobar_levanta_la_restriccion_correcta(self):
        self.ms.registrar_infraccion(self.sid)
        self.ms.registrar_infraccion(self.sid)
        self.ms.registrar_advertencia_vulgaridad(self.sid)
        id_ = self.crear_pendiente()
        otra = TestClient(self.app)
        sid2 = otra.get("/test/sesion").json()["session_id"]
        self.restringir(sid2)
        fin2 = self.ms.obtener_restriccion(sid2)

        r = self.aprobar(id_)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["apelacion"]["estado"], "APROBADA")
        self.assertEqual(r.json()["apelacion"]["moderador_id"], MODERADOR)
        self.assertIsNone(self.ms.obtener_restriccion(self.sid))
        self.assertEqual(self.ms.obtener_restriccion(sid2), fin2)
        self.assertEqual(self.ms.obtener_infracciones(self.sid), 2)
        self.assertEqual(self.ms.obtener_advertencias_vulgaridad(self.sid), 1)

    def test_aprobar_apelacion_expirada(self):
        id_ = self.crear_pendiente()
        self.ms.aplicar_restriccion(self.sid, -1)
        r = self.aprobar(id_)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"]["estado"], "EXPIRADA")
        d = self.moderador.get(f"/api/moderador/apelaciones/{id_}", headers=AUTH)
        self.assertEqual(d.json()["estado"], "EXPIRADA")
        self.assertIsNone(d.json()["moderador_id"])
        self.assertEqual(self.rechazar(id_).status_code, 409)
        self.assertEqual(self.aprobar(id_).status_code, 409)

    def test_aprobar_tras_levantarse_la_restriccion(self):
        id_ = self.crear_pendiente()
        self.ms.levantar_restriccion(self.sid)
        r = self.aprobar(id_)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"]["estado"], "EXPIRADA")

    def test_aprobar_tras_reemplazo_y_la_nueva_sobrevive(self):
        id_ = self.crear_pendiente()
        self.restringir(self.sid, n=3, minutos=15)
        nueva = self.ms.obtener_restriccion(self.sid)
        r = self.aprobar(id_)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"]["estado"], "EXPIRADA")
        self.assertEqual(self.ms.obtener_restriccion(self.sid), nueva)

    def test_doble_aprobacion_y_doble_rechazo(self):
        id_ = self.crear_pendiente()
        self.assertEqual(self.aprobar(id_).status_code, 200)
        self.assertEqual(self.aprobar(id_).status_code, 409)
        self.assertEqual(self.rechazar(id_).status_code, 409)

        otro = TestClient(self.app)
        sid2 = otro.get("/test/sesion").json()["session_id"]
        self.restringir(sid2)
        id2 = self.apelar(client=otro).json()["id"]
        self.assertEqual(self.rechazar(id2).status_code, 200)
        self.assertEqual(self.rechazar(id2).status_code, 409)
        self.assertEqual(self.aprobar(id2).status_code, 409)
        self.assertIsNotNone(self.ms.obtener_restriccion(sid2))

    def test_aprobar_rechazar_inexistente(self):
        self.assertEqual(self.aprobar("nada").status_code, 404)
        self.assertEqual(self.rechazar("nada").status_code, 404)
        self.assertEqual(self.aprobar("x" * 500).status_code, 404)

    def test_dos_aprobaciones_concurrentes_por_http(self):
        id_ = self.crear_pendiente()
        codigos = []

        def llamar():
            cliente = TestClient(self.app)
            codigos.append(
                cliente.post(
                    f"/api/moderador/apelaciones/{id_}/resolucion",
                    headers=AUTH,
                    json={"decision": "APROBADA", "justificacion": JUSTIFICACION},
                ).status_code
            )

        hilos = [threading.Thread(target=llamar) for _ in range(2)]
        [h.start() for h in hilos]
        [h.join(timeout=30) for h in hilos]
        self.assertEqual(sorted(codigos), [200, 409])
        self.assertIsNone(self.ms.obtener_restriccion(self.sid))

    def test_aprobar_y_rechazar_concurrentes_no_se_contradicen(self):
        id_ = self.crear_pendiente()
        codigos = []

        def llamar(decision):
            cliente = TestClient(self.app)
            codigos.append(
                cliente.post(
                    f"/api/moderador/apelaciones/{id_}/resolucion",
                    headers=AUTH,
                    json={"decision": decision, "justificacion": JUSTIFICACION},
                ).status_code
            )

        hilos = [
            threading.Thread(target=llamar, args=(a,))
            for a in ("APROBADA", "RECHAZADA")
        ]
        [h.start() for h in hilos]
        [h.join(timeout=30) for h in hilos]
        self.assertEqual(sorted(codigos), [200, 409])
        estado = self.ap.obtener(id_).estado
        self.assertIn(estado, ("APROBADA", "RECHAZADA"))
        restringido = self.ms.obtener_restriccion(self.sid) is not None
        self.assertEqual(restringido, estado == "RECHAZADA")



class TestHistorialYJustificacion(Base):
    RUTA = "/api/moderador/apelaciones"

    def resuelta(self, decision, justificacion=JUSTIFICACION):
        client = TestClient(self.app)
        sid = client.get("/test/sesion").json()["session_id"]
        self.restringir(sid)
        id_ = self.apelar(client=client).json()["id"]
        r = self.resolver(id_, decision, json={"justificacion": justificacion})
        self.assertEqual(r.status_code, 200, r.text)
        return id_, client

    def fijar_resolucion(self, apelacion_id, minutos):
        from dataclasses import replace
        from datetime import datetime, timedelta, timezone
        actual = self.ap._por_id[apelacion_id]
        self.ap._por_id[apelacion_id] = replace(
            actual,
            fecha_resolucion=datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(minutes=minutos),
        )

    # --- Listados -------------------------------------------------------
    def test_sin_parametro_solo_pendientes_como_antes(self):
        pendiente = self.crear_pendiente()
        self.resuelta("RECHAZADA")
        r = self.moderador.get(self.RUTA, headers=AUTH)
        self.assertEqual(r.status_code, 200)
        self.assertEqual([a["id"] for a in r.json()], [pendiente])
        self.assertEqual(r.json()[0]["estado"], "PENDIENTE")
        self.assertIsNone(r.json()[0]["justificacion"])

    def test_resueltas_incluye_aprobadas_y_rechazadas_con_justificacion(self):
        self.crear_pendiente()
        aprobada, _ = self.resuelta("APROBADA", "Era una cita textual.")
        rechazada, _ = self.resuelta("RECHAZADA", "Insulto directo a otra persona.")
        r = self.moderador.get(self.RUTA, params={"estado": "resueltas"}, headers=AUTH)
        self.assertEqual(r.status_code, 200)
        por_id = {a["id"]: a for a in r.json()}
        self.assertEqual(set(por_id), {aprobada, rechazada})
        self.assertEqual(por_id[aprobada]["estado"], "APROBADA")
        self.assertEqual(por_id[aprobada]["justificacion"], "Era una cita textual.")
        self.assertEqual(por_id[rechazada]["estado"], "RECHAZADA")
        self.assertEqual(por_id[rechazada]["justificacion"], "Insulto directo a otra persona.")
        for a in por_id.values():
            self.assertTrue(a["moderador_id"])
            self.assertIsNotNone(a["fecha_creacion"])
            self.assertIsNotNone(a["fecha_resolucion"])
            self.assertNotIn("session_id", a)

    def test_resueltas_orden_descendente_por_fecha_de_resolucion(self):
        ids = [self.resuelta("RECHAZADA")[0] for _ in range(3)]
        for minutos, id_ in zip((10, 30, 20), ids):
            self.fijar_resolucion(id_, minutos)
        r = self.moderador.get(self.RUTA, params={"estado": "resueltas"}, headers=AUTH)
        self.assertEqual([a["id"] for a in r.json()], [ids[1], ids[2], ids[0]])

    def test_resueltas_limite_de_100(self):
        ids = [self.resuelta("RECHAZADA")[0] for _ in range(102)]
        for minutos, id_ in enumerate(ids):
            self.fijar_resolucion(id_, minutos)
        r = self.moderador.get(self.RUTA, params={"estado": "resueltas"}, headers=AUTH)
        self.assertEqual(len(r.json()), 100)
        self.assertNotIn(ids[0], [a["id"] for a in r.json()])
        self.assertNotIn(ids[1], [a["id"] for a in r.json()])

    def test_resueltas_excluye_expiradas(self):
        client = TestClient(self.app)
        sid = client.get("/test/sesion").json()["session_id"]
        self.restringir(sid)
        expirada = self.apelar(client=client).json()["id"]
        self.ms.levantar_restriccion(sid)
        resuelta, _ = self.resuelta("APROBADA")
        r = self.moderador.get(self.RUTA, params={"estado": "resueltas"}, headers=AUTH)
        self.assertEqual([a["id"] for a in r.json()], [resuelta])
        detalle = self.moderador.get(f"{self.RUTA}/{expirada}", headers=AUTH).json()
        self.assertEqual(detalle["estado"], "EXPIRADA")
        self.assertIsNone(detalle["justificacion"])  # nunca se inventa

    def test_valor_de_estado_no_admitido_es_422(self):
        for valor in ("aprobadas", "PENDIENTE", "expiradas", ""):
            r = self.moderador.get(self.RUTA, params={"estado": valor}, headers=AUTH)
            self.assertEqual(r.status_code, 422, valor)

    def test_resueltas_exige_autenticacion_de_moderador(self):
        self.resuelta("RECHAZADA")
        for headers in (None, {"Authorization": "Bearer " + "z" * 44}):
            r = self.moderador.get(self.RUTA, params={"estado": "resueltas"}, headers=headers)
            self.assertEqual(r.status_code, 401)
            self.assertNotIn(JUSTIFICACION, r.text)
        # La cookie de sesión de un usuario no da acceso.
        r = self.usuario.get(self.RUTA, params={"estado": "resueltas"})
        self.assertEqual(r.status_code, 401)

    # --- Detalle del moderador -------------------------------------------
    def test_detalle_del_moderador_incluye_la_resolucion(self):
        id_, _ = self.resuelta("APROBADA", "Era una cita textual.")
        d = self.moderador.get(f"{self.RUTA}/{id_}", headers=AUTH).json()
        self.assertEqual(d["estado"], "APROBADA")
        self.assertEqual(d["justificacion"], "Era una cita textual.")
        self.assertTrue(d["moderador_id"])
        self.assertIsNotNone(d["fecha_resolucion"])

    # --- Usuario -------------------------------------------------------------
    def test_usuario_ve_la_justificacion_en_detalle_e_historial(self):
        id_, cliente = self.resuelta("APROBADA", "  Era una cita textual.  ")
        for cuerpo in (cliente.get(f"/api/apelaciones/{id_}").json(),
                       cliente.get("/api/apelaciones").json()[0]):
            self.assertEqual(cuerpo["estado"], "APROBADA")
            self.assertEqual(cuerpo["justificacion"], "Era una cita textual.")  # texto registrado (normalizado)
            self.assertNotIn("moderador_id", cuerpo)
            self.assertNotIn("session_id", cuerpo)

    def test_pendiente_sin_justificacion_para_el_usuario(self):
        id_ = self.crear_pendiente()
        cuerpo = self.usuario.get(f"/api/apelaciones/{id_}").json()
        self.assertEqual(cuerpo["estado"], "PENDIENTE")
        self.assertIsNone(cuerpo["justificacion"])

    def test_expirada_sin_justificacion_para_el_usuario(self):
        id_ = self.crear_pendiente()
        self.ms.levantar_restriccion(self.sid)
        cuerpo = self.usuario.get(f"/api/apelaciones/{id_}").json()
        self.assertEqual(cuerpo["estado"], "EXPIRADA")
        self.assertIsNone(cuerpo["justificacion"])

    def test_aislamiento_entre_sesiones(self):
        id_, propietario = self.resuelta("RECHAZADA", "Texto privado de esta sesión.")
        otro = TestClient(self.app)
        otro.get("/test/sesion")
        r = otro.get(f"/api/apelaciones/{id_}")
        self.assertEqual(r.status_code, 404)
        self.assertNotIn("Texto privado", r.text)
        self.assertEqual(otro.get("/api/apelaciones").json(), [])
        self.assertEqual(TestClient(self.app).get(f"/api/apelaciones/{id_}").status_code, 404)
        self.assertEqual(propietario.get(f"/api/apelaciones/{id_}").json()["justificacion"],
                         "Texto privado de esta sesión.")


if __name__ == "__main__":
    unittest.main()
