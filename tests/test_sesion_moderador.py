"""Etapa 4D: sesión de moderador con cookie HttpOnly (sin red ni LLM real).

App mínima con las rutas reales (usuario, moderador, proveedor y sesión), sin
cargar el clasificador. Los relojes del registro y del limitador se controlan
desde la prueba.
"""

import logging
import os
import unittest
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from api import sesion_moderador as sm
from api.agente.herramientas import NOMBRES_PERMITIDOS
from api.apelaciones_store import ApelacionesStore
from api.incidentes_store import IncidentesStore
from api.moderation_store import ModerationStore
from api.rutas_apelaciones import (
    obtener_apelaciones_store,
    obtener_incidentes_store,
    obtener_servicio_agente,
    router_moderador,
    router_proveedor,
    router_usuario,
)
from api.auditoria_apelaciones import RegistroAuditoria
from api.rutas_apelaciones import obtener_registro_auditoria
from api.rutas_resolucion import router_resolucion
from api.rutas_sesion_moderador import router_sesion_moderador
from api.servicio_agente import ServicioAgente

TOKEN = "tok-sesion-" + "q" * 34
PASSWORD = "password-del-moderador-de-prueba"
SECRETO = "secreto-de-sesion-de-prueba-" + "s" * 10
MODERADOR = "mod-sesion"
ORIGEN = "http://localhost:5173"
ENV = {
    "SOCIALTOX_MODERATOR_TOKEN": TOKEN,
    "SOCIALTOX_MODERATOR_ID": MODERADOR,
    "SOCIALTOX_MODERATOR_PASSWORD": PASSWORD,
    "SOCIALTOX_SESSION_SECRET": SECRETO,
}
RUTA_SESION = "/api/moderador/sesion"
JUSTIFICACION = "Revisado por el moderador con sesión de cookie."
PENDIENTES = "/api/moderador/apelaciones"


class Reloj:
    def __init__(self):
        self.ahora = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.ahora

    def avanzar(self, **kw):
        self.ahora += timedelta(**kw)


def atributos_cookie(respuesta, nombre=sm.NOMBRE_COOKIE):
    """Atributos de la cabecera Set-Cookie de `nombre` (en minúsculas)."""
    for cabecera in respuesta.headers.get_list("set-cookie"):
        cookie = SimpleCookie()
        cookie.load(cabecera)
        if nombre in cookie:
            morsel = cookie[nombre]
            return morsel, cabecera.lower()
    return None, None


class Base(unittest.TestCase):
    def setUp(self):
        p = patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)

        self.reloj = Reloj()
        self.registro = sm.RegistroSesiones(reloj=self.reloj)
        self.limitador = sm.LimitadorIntentos(reloj=self.reloj)
        for nombre, valor in (("registro_sesiones", self.registro), ("limitador_login", self.limitador)):
            q = patch.object(sm, nombre, valor)
            q.start()
            self.addCleanup(q.stop)

        self.ms = ModerationStore()
        self.inc = IncidentesStore()
        self.ap = ApelacionesStore(self.ms, self.inc)
        app = FastAPI()
        app.add_middleware(SessionMiddleware, secret_key="secreto-cookie-usuario-de-prueba")
        for router in (router_usuario, router_moderador, router_proveedor, router_sesion_moderador,
                       router_resolucion):
            app.include_router(router)
        self.auditoria = RegistroAuditoria()
        app.dependency_overrides[obtener_registro_auditoria] = lambda: self.auditoria
        app.dependency_overrides[obtener_apelaciones_store] = lambda: self.ap
        app.dependency_overrides[obtener_incidentes_store] = lambda: self.inc
        app.dependency_overrides[obtener_servicio_agente] = lambda: None

        @app.get("/test/sesion")
        def sesion(request: Request):
            request.session.setdefault("session_id", str(uuid4()))
            return {"session_id": request.session["session_id"]}

        self.app = app
        self.cliente = TestClient(app)

    # --- utilidades ---
    def login(self, password=PASSWORD, cliente=None, origen=ORIGEN, **kw):
        headers = {"Origin": origen} if origen else {}
        headers.update(kw.pop("headers", {}))
        return (cliente or self.cliente).post(RUTA_SESION, json={"password": password}, headers=headers, **kw)

    def entrar(self, cliente=None):
        r = self.login(cliente=cliente)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["csrf_token"]

    def cabeceras(self, csrf, origen=ORIGEN):
        h = {"X-CSRF-Token": csrf}
        if origen:
            h["Origin"] = origen
        return h

    def crear_pendiente(self):
        usuario = TestClient(self.app)
        sid = usuario.get("/test/sesion").json()["session_id"]
        fin = self.ms.aplicar_restriccion(sid, 5)
        self.inc.registrar(
            sid,
            {"comentario": "c", "categoria_predicha": "OFG",
             "probabilidades": {"OFG": 0.9, "NO": 0.1}, "margen": 0.5},
            {"infracciones": 2, "estado": "RESTRINGIDO", "duracion_minutos": 5,
             "fecha_fin": fin.isoformat(), "tipo_infraccion": "DIRECTA"},
        )
        r = usuario.post("/api/apelaciones", json={"motivo": "fue un error"})
        self.assertEqual(r.status_code, 201)
        return r.json()["id"], usuario


class TestLogin(Base):
    def test_1_login_correcto(self):
        r = self.login()
        self.assertEqual(r.status_code, 200)
        datos = r.json()
        self.assertEqual(set(datos), {"autenticado", "moderador_id", "expira", "csrf_token"})
        self.assertTrue(datos["autenticado"])
        self.assertEqual(datos["moderador_id"], MODERADOR)
        self.assertGreaterEqual(len(datos["csrf_token"]), 32)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertNotIn(PASSWORD, r.text)
        self.assertNotIn(TOKEN, r.text)
        self.assertEqual(self.registro.activas(), 1)

    def test_2_password_incorrecta_respuesta_generica(self):
        respuestas = [
            self.login("otra-password-cualquiera-xyz"),
            self.login(TOKEN),  # el token Bearer NO sirve como contraseña
            self.cliente.post(RUTA_SESION, json={"usuario": "x"}, headers={"Origin": ORIGEN}),
            self.cliente.post(RUTA_SESION, json={"password": ""}, headers={"Origin": ORIGEN}),
        ]
        for r in respuestas:
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.json(), {"detail": "Credenciales no válidas."})
            self.assertIsNone(atributos_cookie(r)[0])
        self.assertEqual(self.registro.activas(), 0)

    def test_2_no_se_registra_la_password_en_los_logs(self):
        with self.assertLogs("api.rutas_sesion_moderador", level=logging.WARNING) as logs:
            self.login("password-equivocada-que-no-debe-salir")
        self.assertNotIn("password-equivocada", "\n".join(logs.output))

    def test_3_configuracion_ausente_o_invalida_falla_cerrado(self):
        casos = [
            {"SOCIALTOX_MODERATOR_PASSWORD": ""},
            {"SOCIALTOX_MODERATOR_PASSWORD": "corta"},
            {"SOCIALTOX_MODERATOR_PASSWORD": "cambia-este-password-del-moderador"},
            {"SOCIALTOX_MODERATOR_PASSWORD": TOKEN},  # igual al token Bearer
            {"SOCIALTOX_MODERATOR_PASSWORD": SECRETO},  # igual al secreto de sesión
            {"SOCIALTOX_MODERATOR_ID": ""},
            {"SOCIALTOX_SESSION_SECRET": ""},
        ]
        for cambio in casos:
            with patch.dict(os.environ, cambio):
                password = cambio.get("SOCIALTOX_MODERATOR_PASSWORD", PASSWORD)
                r = self.login(password or "x")
                self.assertEqual(r.status_code, 503, cambio)
                self.assertEqual(r.json(), {"detail": "Servicio no disponible."})
                self.assertIsNone(atributos_cookie(r)[0])

    def test_3_cookie_existente_con_configuracion_retirada_no_sirve(self):
        csrf = self.entrar()
        with patch.dict(os.environ, {"SOCIALTOX_MODERATOR_PASSWORD": ""}):
            self.assertEqual(self.cliente.get(PENDIENTES, headers=self.cabeceras(csrf)).status_code, 503)

    def test_login_nuevo_revoca_la_sesion_anterior(self):
        self.entrar()
        vieja = self.cliente.cookies.get(sm.NOMBRE_COOKIE)
        csrf = self.entrar()
        nueva = self.cliente.cookies.get(sm.NOMBRE_COOKIE)
        self.assertNotEqual(vieja, nueva)
        self.assertEqual(self.registro.activas(), 1)
        otro = TestClient(self.app, cookies={sm.NOMBRE_COOKIE: vieja})
        self.assertEqual(otro.get(PENDIENTES, headers=self.cabeceras(csrf)).status_code, 401)


class TestCookie(Base):
    def test_4_atributos_de_la_cookie(self):
        r = self.login()
        morsel, cruda = atributos_cookie(r)
        self.assertIsNotNone(morsel)
        self.assertIn("httponly", cruda)
        self.assertEqual(morsel["samesite"].lower(), "lax")
        self.assertEqual(morsel["path"], "/api/moderador")
        self.assertEqual(int(morsel["max-age"]), 2 * 3600)
        self.assertNotIn("secure", cruda)  # http: sin Secure
        for prohibido in (PASSWORD, TOKEN, SECRETO, r.json()["csrf_token"]):
            self.assertNotIn(prohibido, morsel.value)

    def test_4_secure_con_https(self):
        https = TestClient(self.app, base_url="https://testserver")
        morsel, cruda = atributos_cookie(self.login(cliente=https))
        self.assertIn("secure", cruda)

    def test_5_independiente_de_la_cookie_del_usuario(self):
        self.cliente.get("/test/sesion")
        usuario = self.cliente.cookies.get("session")
        self.assertIsNotNone(usuario)
        r = self.login()
        morsel, _ = atributos_cookie(r)
        self.assertNotEqual(sm.NOMBRE_COOKIE, "session")
        self.assertEqual(self.cliente.cookies.get("session"), usuario)  # intacta
        # La cookie del usuario sola no da acceso al área del moderador.
        solo_usuario = TestClient(self.app, cookies={"session": usuario})
        self.assertEqual(solo_usuario.get(PENDIENTES, headers={"Origin": ORIGEN}).status_code, 401)
        # La cookie del moderador no se envía a las rutas del usuario (Path).
        r = self.cliente.get("/api/apelaciones")
        self.assertNotIn(sm.NOMBRE_COOKIE, r.request.headers.get("cookie", ""))
        r = self.cliente.get(PENDIENTES)
        self.assertIn(sm.NOMBRE_COOKIE, r.request.headers.get("cookie", ""))

    def test_5_la_cookie_de_moderador_no_crea_sesion_de_usuario(self):
        self.entrar()
        self.assertIsNone(self.cliente.cookies.get("session"))


class TestAcceso(Base):
    def test_6_acceso_con_cookie_valida(self):
        csrf = self.entrar()
        r = self.cliente.get(PENDIENTES, headers=self.cabeceras(csrf))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), [])
        s = self.cliente.get(RUTA_SESION, headers={"Origin": ORIGEN})
        self.assertEqual(s.status_code, 200)
        self.assertEqual(s.json()["csrf_token"], csrf)

    def test_6_la_decision_registra_el_moderador_configurado(self):
        id_, _ = self.crear_pendiente()
        csrf = self.entrar()
        r = self.cliente.post(f"{PENDIENTES}/{id_}/resolucion", headers=self.cabeceras(csrf),
                              json={"decision": "RECHAZADA", "justificacion": JUSTIFICACION})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["apelacion"]["moderador_id"], MODERADOR)
        [decision] = self.auditoria.decisiones(id_)
        self.assertEqual((decision.moderador_id, decision.justificacion), (MODERADOR, JUSTIFICACION))

    def test_7_cookie_invalida(self):
        csrf = self.entrar()
        buena = self.cliente.cookies.get(sm.NOMBRE_COOKIE)
        sid = sm.leer_sid(buena, SECRETO, 7200)
        invalidas = [
            "basura",
            buena[:-2] + ("AA" if not buena.endswith("AA") else "BB"),  # firma alterada
            sm.firmar_sid(sid, "otro-secreto-distinto-" + "x" * 20),  # otra clave
            sm.URLSafeTimedSerializer(SECRETO).dumps({"sid": sid}),  # sin la sal propia
            sm.firmar_sid("sid-que-no-existe", SECRETO),  # firma válida, sesión inexistente
        ]
        for valor in invalidas:
            otro = TestClient(self.app, cookies={sm.NOMBRE_COOKIE: valor})
            r = otro.get(PENDIENTES, headers=self.cabeceras(csrf))
            self.assertEqual(r.status_code, 401, valor[:20])
            self.assertEqual(otro.get(RUTA_SESION, headers={"Origin": ORIGEN}).status_code, 401)

    def test_8_logout_revoca_la_sesion_en_el_servidor(self):
        csrf = self.entrar()
        copia = self.cliente.cookies.get(sm.NOMBRE_COOKIE)
        r = self.cliente.delete(RUTA_SESION, headers=self.cabeceras(csrf))
        self.assertEqual(r.status_code, 204)
        morsel, cruda = atributos_cookie(r)
        self.assertIn("max-age=0", cruda)  # el navegador la borra
        self.assertEqual(self.registro.activas(), 0)
        # Una copia de la cookie (firma válida) ya no sirve: está revocada.
        robada = TestClient(self.app, cookies={sm.NOMBRE_COOKIE: copia})
        self.assertEqual(robada.get(PENDIENTES, headers=self.cabeceras(csrf)).status_code, 401)
        self.assertEqual(robada.get(RUTA_SESION, headers={"Origin": ORIGEN}).status_code, 401)

    def test_8_logout_sin_csrf_no_cierra_la_sesion(self):
        csrf = self.entrar()
        r = self.cliente.delete(RUTA_SESION, headers={"Origin": ORIGEN})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.registro.activas(), 1)
        self.assertEqual(self.cliente.get(PENDIENTES, headers=self.cabeceras(csrf)).status_code, 200)

    def test_8_logout_sin_sesion_es_idempotente(self):
        r = self.cliente.delete(RUTA_SESION, headers={"Origin": ORIGEN})
        self.assertEqual(r.status_code, 204)

    def test_9_sesion_expirada_en_el_servidor(self):
        csrf = self.entrar()
        self.reloj.avanzar(hours=2, seconds=1)
        self.assertEqual(self.cliente.get(PENDIENTES, headers=self.cabeceras(csrf)).status_code, 401)
        self.assertEqual(self.registro.activas(), 0)

    def test_9_firma_caducada(self):
        csrf = self.entrar()
        ahora = datetime.now(timezone.utc).timestamp()
        with patch("itsdangerous.timed.time.time", return_value=ahora + 2 * 3600 + 5):
            r = self.cliente.get(PENDIENTES, headers=self.cabeceras(csrf))
        self.assertEqual(r.status_code, 401)


class TestCsrfYOrigen(Base):
    def test_10_login_desde_origen_no_autorizado_o_sin_origin(self):
        for origen in ("https://atacante.example", "http://localhost:5174", "null", None):
            r = self.login(origen=origen)
            self.assertEqual(r.status_code, 403, origen)
            self.assertIsNone(atributos_cookie(r)[0])
        # Ni siquiera con Sec-Fetch-Site: el login exige Origin explícito.
        r = self.login(origen=None, headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.registro.activas(), 0)

    def test_10_el_otro_origen_permitido_tambien_sirve(self):
        self.assertEqual(self.login(origen="http://127.0.0.1:5173").status_code, 200)

    def test_10_uso_de_la_cookie_desde_otro_origen(self):
        csrf = self.entrar()
        for origen in ("https://atacante.example", "null"):
            r = self.cliente.get(PENDIENTES, headers=self.cabeceras(csrf, origen=origen))
            self.assertEqual(r.status_code, 403, origen)
            self.assertEqual(self.cliente.get(RUTA_SESION, headers={"Origin": origen}).status_code, 403)
        # Sin Origin ni Sec-Fetch-Site (p. ej. un script fuera del navegador).
        self.assertEqual(self.cliente.get(PENDIENTES, headers={"X-CSRF-Token": csrf}).status_code, 403)
        # Sin Origin pero el navegador dice same-origin (proxy de Vite).
        r = self.cliente.get(PENDIENTES, headers={"X-CSRF-Token": csrf, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(r.status_code, 200)
        r = self.cliente.get(PENDIENTES, headers={"X-CSRF-Token": csrf, "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status_code, 403)

    def test_11_csrf_obligatorio_en_operaciones(self):
        id_, _ = self.crear_pendiente()
        csrf = self.entrar()
        otra = TestClient(self.app)
        csrf_ajeno = self.entrar(cliente=otra)
        for headers in ({"Origin": ORIGEN}, self.cabeceras("x" * 43), self.cabeceras(csrf_ajeno)):
            self.assertEqual(self.cliente.get(PENDIENTES, headers=headers).status_code, 403)
            r = self.cliente.post(f"{PENDIENTES}/{id_}/resolucion", headers=headers,
                                  json={"decision": "APROBADA", "justificacion": JUSTIFICACION})
            self.assertEqual(r.status_code, 403)
        self.assertEqual(self.ap.obtener(id_).estado, "PENDIENTE")  # nada cambió

    def test_11_login_exige_json(self):
        for tipo, cuerpo in (
            ("application/x-www-form-urlencoded", f"password={PASSWORD}"),
            ("text/plain", PASSWORD),
            ("multipart/form-data; boundary=x", "--x--"),
        ):
            r = self.cliente.post(RUTA_SESION, content=cuerpo,
                                  headers={"Origin": ORIGEN, "Content-Type": tipo})
            self.assertEqual(r.status_code, 415, tipo)
            self.assertIsNone(atributos_cookie(r)[0])

    def test_11_get_de_sesion_sin_cookie_no_entrega_token(self):
        r = self.cliente.get(RUTA_SESION, headers={"Origin": ORIGEN})
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("csrf_token", r.text)


class TestFuerzaBruta(Base):
    def test_12_limite_de_intentos_fallidos(self):
        for _ in range(sm.MAX_FALLOS_POR_CLIENTE):
            self.assertEqual(self.login("mal-password-" + "z" * 10).status_code, 401)
        r = self.login()  # incluso con la contraseña correcta
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json(), {"detail": "Demasiados intentos. Inténtalo más tarde."})
        self.assertGreater(int(r.headers["retry-after"]), 0)
        self.assertIsNone(atributos_cookie(r)[0])
        self.reloj.avanzar(minutes=15, seconds=1)
        self.assertEqual(self.login().status_code, 200)

    def test_12_un_login_correcto_reinicia_los_fallos_del_cliente(self):
        for _ in range(sm.MAX_FALLOS_POR_CLIENTE - 1):
            self.login("mal-password-" + "z" * 10)
        self.assertEqual(self.login().status_code, 200)
        for _ in range(sm.MAX_FALLOS_POR_CLIENTE - 1):
            self.assertEqual(self.login("mal-password-" + "z" * 10).status_code, 401)

    def test_12_limite_global_entre_clientes(self):
        limitador = sm.LimitadorIntentos(reloj=self.reloj, max_por_cliente=100, max_global=3)
        for i in range(3):
            limitador.registrar_fallo(f"10.0.0.{i}")
        with self.assertRaises(sm.DemasiadosIntentosError):
            limitador.comprobar("10.0.0.99")


class TestCompatibilidad(Base):
    def test_13_bearer_sigue_funcionando_sin_origin_ni_csrf(self):
        r = self.cliente.get(PENDIENTES, headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(r.status_code, 200)

    def test_13_bearer_incorrecto_no_cae_a_la_cookie(self):
        csrf = self.entrar()
        h = {**self.cabeceras(csrf), "Authorization": "Bearer " + "x" * 44}
        self.assertEqual(self.cliente.get(PENDIENTES, headers=h).status_code, 401)

    def test_13_sin_credenciales_y_sin_configuracion(self):
        vacio = {k: "" for k in ENV}
        with patch.dict(os.environ, vacio):
            self.assertEqual(TestClient(self.app).get(PENDIENTES).status_code, 503)
        # Con solo la sesión configurada (sin token): sin credenciales -> 401.
        with patch.dict(os.environ, {"SOCIALTOX_MODERATOR_TOKEN": ""}):
            self.assertEqual(TestClient(self.app).get(PENDIENTES).status_code, 401)
            csrf = self.entrar()
            self.assertEqual(self.cliente.get(PENDIENTES, headers=self.cabeceras(csrf)).status_code, 200)

    def test_14_todos_los_endpoints_del_moderador_con_cookie(self):
        id_, _ = self.crear_pendiente()
        csrf = self.entrar()
        h = self.cabeceras(csrf)
        esperado = [
            ("GET", PENDIENTES, 200),
            ("GET", f"{PENDIENTES}/{id_}", 200),
            # Sin servicio del agente: la autorización pasa y responde 503 propio.
            ("POST", f"{PENDIENTES}/{id_}/analisis", 503),
            ("GET", f"{PENDIENTES}/{id_}/analisis", 503),
            ("GET", "/api/moderador/proveedor-llm/uso", 200),
            ("POST", f"{PENDIENTES}/{id_}/recomendacion", 503),
            ("GET", f"{PENDIENTES}/{id_}/auditoria", 200),
            # Retiradas en 4F: autenticadas, pero 410 sin tocar la apelación.
            ("POST", f"{PENDIENTES}/{id_}/aprobar", 410),
            ("POST", f"{PENDIENTES}/{id_}/rechazar", 410),
            ("POST", f"{PENDIENTES}/{id_}/resolucion", 200),
        ]
        cuerpo = {"decision": "APROBADA", "justificacion": JUSTIFICACION}
        for metodo, ruta, codigo in esperado:
            r = self.cliente.request(metodo, ruta, headers=h, json=cuerpo if ruta.endswith("/resolucion") else None)
            self.assertEqual(r.status_code, codigo, (metodo, ruta, r.text))
            # Sin credenciales siguen cerradas.
            self.assertEqual(TestClient(self.app).request(metodo, ruta).status_code, 401, ruta)
        self.assertEqual(self.ap.obtener(id_).estado, "APROBADA")
        id2, _ = self.crear_pendiente()
        r = self.cliente.post(f"{PENDIENTES}/{id2}/resolucion", headers=h,
                              json={"decision": "RECHAZADA", "justificacion": JUSTIFICACION})
        self.assertEqual(r.status_code, 200)

    def test_15_rutas_de_usuario_intactas(self):
        id_, usuario = self.crear_pendiente()
        self.entrar(cliente=usuario)  # el mismo navegador inicia sesión de moderador
        self.assertEqual(usuario.get("/api/apelaciones").status_code, 200)
        self.assertEqual(usuario.get(f"/api/apelaciones/{id_}").json()["estado"], "PENDIENTE")
        self.assertEqual(usuario.post("/api/apelaciones", json={"motivo": "otra"}).status_code, 409)
        # La cookie de usuario no se ve afectada por el login ni por el logout.
        antes = usuario.cookies.get("session")
        csrf = usuario.get(RUTA_SESION, headers={"Origin": ORIGEN}).json()["csrf_token"]
        usuario.delete(RUTA_SESION, headers=self.cabeceras(csrf))
        self.assertEqual(usuario.cookies.get("session"), antes)
        self.assertEqual(usuario.get(f"/api/apelaciones/{id_}").status_code, 200)

    def test_16_el_agente_sigue_sin_capacidad_de_resolver(self):
        for prohibida in ("aprobar_apelacion", "rechazar_apelacion", "levantar_restriccion",
                          "iniciar_sesion", "crear_sesion"):
            self.assertNotIn(prohibida, NOMBRES_PERMITIDOS)
        for atributo in ("aprobar", "rechazar", "resolver", "iniciar_sesion"):
            self.assertFalse(hasattr(ServicioAgente, atributo), atributo)
        # Los módulos del agente no usan la sesión de moderador.
        from pathlib import Path
        carpeta = Path(__file__).resolve().parent.parent / "api" / "agente"
        for archivo in carpeta.glob("*.py"):
            texto = archivo.read_text(encoding="utf-8")
            self.assertNotIn("sesion_moderador", texto, archivo.name)
            self.assertNotIn("auth_moderador", texto, archivo.name)


class TestRegistro(unittest.TestCase):
    def test_tope_de_sesiones_descarta_la_mas_antigua(self):
        reloj = Reloj()
        registro = sm.RegistroSesiones(reloj=reloj, max_sesiones=2)
        a = registro.crear("m")
        reloj.avanzar(seconds=1)
        registro.crear("m")
        registro.crear("m")
        self.assertIsNone(registro.obtener(a.sid))
        self.assertEqual(registro.activas(), 2)

    def test_password_en_tiempo_constante_y_unicode(self):
        self.assertTrue(sm.password_correcta("ñandú-€-segura-123", "ñandú-€-segura-123"))
        self.assertFalse(sm.password_correcta("ñandú", "ñandú-€-segura-123"))


if __name__ == "__main__":
    unittest.main()
