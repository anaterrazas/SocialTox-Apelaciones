"""Integración con api.main real. El clasificador se sustituye por un stub
(solo si el módulo real no está cargado) para no cargar el modelo en memoria.
Comprueba que /api/sesion refleja el desbloqueo tras aprobar."""

import os
import sys
import types
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

TOKEN = "tok-integracion-" + "k" * 30
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ENV = {
    "SOCIALTOX_SESSION_SECRET": "secreto-de-sesion-para-pruebas-" + "z" * 8,
    "SOCIALTOX_MODERATOR_TOKEN": TOKEN,
    "SOCIALTOX_MODERATOR_ID": "mod-integracion",
    "SOCIALTOX_MODERATOR_PASSWORD": "password-de-prueba-integracion",
}

# Únicas rutas bajo /api/moderador que NO exigen autorización previa (Etapa 4D):
# el login y el logout no pueden exigir una sesión. Se protegen con Origin
# obligatorio, JSON, CSRF y límite de intentos (tests/test_sesion_moderador.py).
# Lista CERRADA: añadir otra ruta aquí exige justificarlo.
RUTAS_PUBLICAS_MODERADOR = frozenset(
    {("POST", "/api/moderador/sesion"), ("DELETE", "/api/moderador/sesion")}
)
NOMBRE_MODELO = "src.models.offendes_moderacion"
_stub_instalado = False
main = None


def setUpModule():
    global _stub_instalado, main
    if NOMBRE_MODELO not in sys.modules:
        stub = types.ModuleType(NOMBRE_MODELO)
        stub.analizar_comentario = lambda comentario: {}
        sys.modules[NOMBRE_MODELO] = stub
        _stub_instalado = True
    with patch.dict(os.environ, ENV):
        import api.main as modulo

        main = modulo


def tearDownModule():
    if _stub_instalado:
        sys.modules.pop(NOMBRE_MODELO, None)


def resultado_ofensivo(comentario):
    return {
        "comentario": comentario,
        "categoria_predicha": "OFG",
        "probabilidad_OFG": 0.9,
        "probabilidades": {"NO": 0.03, "NOE": 0.03, "OFG": 0.9, "OFP": 0.04},
        "margen": 0.86,
    }


class TestIntegracion(unittest.TestCase):
    def setUp(self):
        p = patch.dict(os.environ, ENV)
        p.start()
        self.addCleanup(p.stop)
        self.usuario = TestClient(main.app)
        self.moderador = TestClient(main.app)

    def analizar(self, texto):
        with patch.object(
            main, "analizar_comentario", side_effect=resultado_ofensivo
        ):
            return self.usuario.post("/api/analizar", json={"comentario": texto})

    def test_flujo_completo_apelacion_aprobada(self):
        self.assertEqual(self.analizar("uno").json()["moderacion"]["estado"], "ADVERTENCIA")
        self.assertEqual(self.analizar("dos").json()["moderacion"]["estado"], "RESTRINGIDO")
        self.assertEqual(self.analizar("tres").status_code, 429)

        sesion = self.usuario.get("/api/sesion").json()
        self.assertEqual(sesion["estado"], "RESTRINGIDO")
        self.assertEqual(sesion["infracciones"], 2)

        r = self.usuario.post("/api/apelaciones", json={"motivo": "me equivoqué"})
        self.assertEqual(r.status_code, 201)
        id_ = r.json()["id"]

        pendientes = self.moderador.get("/api/moderador/apelaciones", headers=AUTH)
        self.assertIn(id_, [a["id"] for a in pendientes.json()])
        detalle = self.moderador.get(f"/api/moderador/apelaciones/{id_}", headers=AUTH)
        self.assertEqual(detalle.json()["incidente"]["comentario"], "dos")

        r = self.moderador.post(
            f"/api/moderador/apelaciones/{id_}/resolucion", headers=AUTH,
            json={"decision": "APROBADA", "justificacion": "Revisado por el moderador."},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["apelacion"]["estado"], "APROBADA")

        sesion = self.usuario.get("/api/sesion").json()
        self.assertEqual(sesion["estado"], "ACTIVO")
        self.assertEqual(sesion["infracciones"], 2)  # contadores intactos
        self.assertEqual(
            self.usuario.get(f"/api/apelaciones/{id_}").json()["estado"], "APROBADA"
        )

    def test_rechazo_mantiene_restriccion(self):
        self.analizar("uno")
        self.analizar("dos")
        id_ = self.usuario.post("/api/apelaciones", json={"motivo": "m"}).json()["id"]
        r = self.moderador.post(
            f"/api/moderador/apelaciones/{id_}/resolucion", headers=AUTH,
            json={"decision": "RECHAZADA", "justificacion": "Revisado por el moderador."},
        )
        self.assertEqual(r.status_code, 200)
        sesion = self.usuario.get("/api/sesion").json()
        self.assertEqual(sesion["estado"], "RESTRINGIDO")
        self.assertEqual(self.usuario.post("/api/apelaciones", json={"motivo": "otra"}).status_code, 409)

    def test_rutas_existentes_siguen_igual(self):
        self.assertEqual(self.usuario.get("/").status_code, 200)
        self.assertEqual(self.usuario.get("/api/salud").json()["estado"], "correcto")
        self.assertEqual(self.usuario.get("/api/estadisticas").status_code, 200)

    def test_area_moderador_cerrada_sin_token_o_sin_configuracion(self):
        self.assertEqual(self.moderador.get("/api/moderador/apelaciones").status_code, 401)
        with patch.dict(os.environ, {"SOCIALTOX_MODERATOR_TOKEN": ""}):
            self.assertEqual(
                self.moderador.get("/api/moderador/apelaciones", headers=AUTH).status_code, 503
            )

    def test_main_falla_al_iniciar_sin_secreto_de_sesion(self):
        from api.config import ConfiguracionError, obtener_session_secret

        with patch.dict(os.environ, {"SOCIALTOX_SESSION_SECRET": ""}):
            with self.assertRaises(ConfiguracionError):
                obtener_session_secret()


def rutas_moderador_sin_proteccion(app):
    """Recorre los paths publicados en OpenAPI bajo /api/moderador y devuelve
    los (método, path, estado) que NO respondieron 401 sin Authorization."""
    cliente = TestClient(app)
    paths = app.openapi()["paths"]
    encontrados = 0
    sin_proteccion = []
    for path, operaciones in paths.items():
        if not path.startswith("/api/moderador"):
            continue
        url = path.replace("{", "").replace("}", "")  # parámetros de ruta
        for metodo in operaciones:
            if metodo not in ("get", "post", "put", "patch", "delete"):
                continue
            if (metodo.upper(), path) in RUTAS_PUBLICAS_MODERADOR:
                continue
            encontrados += 1
            respuesta = cliente.request(metodo.upper(), url, json={})
            if respuesta.status_code != 401:
                sin_proteccion.append(
                    (metodo.upper(), path, respuesta.status_code)
                )
    return encontrados, sin_proteccion


class TestProteccionRutasModerador(unittest.TestCase):
    def setUp(self):
        p = patch.dict(os.environ, ENV)  # configuración de moderador válida
        p.start()
        self.addCleanup(p.stop)

    def test_todas_las_rutas_del_moderador_exigen_autorizacion(self):
        encontradas, sin_proteccion = rutas_moderador_sin_proteccion(main.app)
        self.assertGreater(encontradas, 0)  # evita una prueba vacía
        self.assertEqual(sin_proteccion, [])

    def test_detecta_una_ruta_nueva_sin_proteccion(self):
        from fastapi import APIRouter, FastAPI, Depends
        from api.auth_moderador import requerir_moderador

        app = FastAPI()
        protegido = APIRouter(
            prefix="/api/moderador", dependencies=[Depends(requerir_moderador)]
        )

        @protegido.get("/protegida")
        def protegida():
            return {}

        descuidado = APIRouter(prefix="/api/moderador")

        @descuidado.get("/nueva/{identificador}")
        def nueva(identificador: str):
            return {}

        app.include_router(protegido)
        app.include_router(descuidado)
        encontradas, sin_proteccion = rutas_moderador_sin_proteccion(app)
        self.assertEqual(encontradas, 2)
        self.assertEqual(
            sin_proteccion, [("GET", "/api/moderador/nueva/{identificador}", 200)]
        )

    def test_las_excepciones_publicas_existen_y_no_dan_acceso(self):
        paths = main.app.openapi()["paths"]
        publicadas = {
            (m.upper(), p) for p, ops in paths.items() for m in ops
            if (m.upper(), p) in RUTAS_PUBLICAS_MODERADOR
        }
        self.assertEqual(publicadas, RUTAS_PUBLICAS_MODERADOR)
        cliente = TestClient(main.app)
        # Sin Origin autorizado ni contraseña: nada se concede.
        self.assertEqual(cliente.post("/api/moderador/sesion", json={}).status_code, 403)
        self.assertEqual(cliente.delete("/api/moderador/sesion").status_code, 403)
        self.assertNotIn("set-cookie", cliente.post("/api/moderador/sesion", json={}).headers)

    def test_las_rutas_publicas_no_se_consideran_administrativas(self):
        paths = main.app.openapi()["paths"]
        fuera = [p for p in paths if "moderador" in p and not p.startswith("/api/moderador")]
        self.assertEqual(fuera, [])


if __name__ == "__main__":
    unittest.main()
