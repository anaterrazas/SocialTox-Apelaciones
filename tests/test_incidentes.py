"""Pruebas de incidentes y desbloqueo. Ejecutar desde la raíz:

    python -m unittest discover -s tests -t . -v
(también compatibles con pytest si se instala)
"""

import copy
import unittest
from datetime import datetime, timedelta, timezone

from api.incidentes_store import (
    IncidentesStore,
    MAX_INCIDENTES_POR_SESION,
    MAX_LONGITUD_COMENTARIO,
)
from api.moderation_service import evaluar_moderacion
from api.moderation_store import ModerationStore


def modelo(categoria="OFG", comentario="texto de prueba"):
    probs = {"NO": 0.1, "NOE": 0.1, "OFG": 0.1, "OFP": 0.1}
    probs[categoria] = 0.7
    return {
        "comentario": comentario,
        "categoria_predicha": categoria,
        "probabilidad_OFG": probs["OFG"],
        "probabilidades": probs,
        "margen": 0.6,
        "accion_recomendada": "X",
    }


def moderacion_restringida(n=2, minutos=1):
    fin = datetime.now(timezone.utc) + timedelta(minutes=minutos)
    return {
        "infracciones": n,
        "estado": "RESTRINGIDO",
        "duracion_minutos": minutos,
        "fecha_fin": fin.isoformat(),
        "mensaje": "x",
        "categoria_predicha": "OFG",
        "confianza": 0.7,
        "margen": 0.6,
        "tipo_infraccion": "DIRECTA",
        "advertencias_vulgaridad": 0,
    }


def moderacion_advertencia():
    return {
        "infracciones": 1,
        "estado": "ADVERTENCIA",
        "mensaje": "x",
        "tipo_infraccion": "DIRECTA",
    }


class TestIncidentes(unittest.TestCase):
    def setUp(self):
        self.store = IncidentesStore()

    def test_registro_basico(self):
        inc = self.store.registrar("s1", modelo(), moderacion_restringida())
        self.assertIsNotNone(inc)
        self.assertEqual(inc.session_id, "s1")
        self.assertEqual(inc.categoria, "OFG")
        self.assertEqual(inc.estado_moderacion, "RESTRINGIDO")
        self.assertEqual(inc.tipo_infraccion, "DIRECTA")
        self.assertEqual(inc.numero_infraccion, 2)
        self.assertEqual(inc.margen, 0.6)
        self.assertIsNotNone(inc.fecha_fin_restriccion)
        self.assertEqual(inc.fecha_utc.tzinfo, timezone.utc)
        self.assertEqual(len(self.store.historial("s1")), 1)

    def test_advertencia_sin_fecha_fin(self):
        inc = self.store.registrar("s1", modelo(), moderacion_advertencia())
        self.assertIsNone(inc.fecha_fin_restriccion)
        self.assertIsNone(self.store.ultimo_restringido("s1"))

    def test_comentario_truncado(self):
        inc = self.store.registrar(
            "s1", modelo(comentario="a" * 5000), moderacion_restringida()
        )
        self.assertEqual(len(inc.comentario), MAX_LONGITUD_COMENTARIO)

    def test_no_registra_no_infracciones(self):
        permitido = {"estado": "PERMITIDO", "tipo_infraccion": None, "infracciones": 0}
        vulgar = {"estado": "ADVERTENCIA_VULGAR", "tipo_infraccion": None, "infracciones": 0}
        ya_restringido = {
            "infracciones": 2,
            "estado": "RESTRINGIDO",
            "fecha_fin": datetime.now(timezone.utc).isoformat(),
            "mensaje": "x",
            "tipo_infraccion": "DIRECTA",
        }
        for mod in (permitido, vulgar, ya_restringido):
            self.assertIsNone(self.store.registrar("s1", modelo(), mod))
        self.assertEqual(self.store.historial("s1"), [])

    def test_aislamiento_entre_sesiones(self):
        self.store.registrar("s1", modelo(), moderacion_restringida(2))
        self.store.registrar("s2", modelo(), moderacion_restringida(3))
        self.store.registrar("s2", modelo(), moderacion_restringida(4))
        self.assertEqual(len(self.store.historial("s1")), 1)
        self.assertEqual(len(self.store.historial("s2")), 2)
        self.assertEqual(self.store.historial("otra"), [])
        self.assertEqual(self.store.ultimo_restringido("s1").numero_infraccion, 2)
        self.assertEqual(self.store.ultimo_restringido("s2").numero_infraccion, 4)

    def test_ultimo_restringido_ignora_advertencias(self):
        self.store.registrar("s1", modelo(), moderacion_restringida(2))
        self.store.registrar("s1", modelo(), moderacion_advertencia())
        self.assertEqual(self.store.ultimo_restringido("s1").numero_infraccion, 2)

    def test_limite_50(self):
        for n in range(MAX_INCIDENTES_POR_SESION + 10):
            self.store.registrar("s1", modelo(), moderacion_restringida(n + 1))
        hist = self.store.historial("s1")
        self.assertEqual(len(hist), 50)
        self.assertEqual(hist[0].numero_infraccion, 11)  # los más antiguos salen
        self.assertEqual(hist[-1].numero_infraccion, 60)

    def test_copias_seguras(self):
        self.store.registrar("s1", modelo(), moderacion_restringida())
        h = self.store.historial("s1")
        h[0].probabilidades["OFG"] = 0.0
        h.clear()
        self.assertEqual(self.store.historial("s1")[0].probabilidades["OFG"], 0.7)
        with self.assertRaises(Exception):
            self.store.historial("s1")[0].categoria = "NO"

    def test_no_modifica_entradas(self):
        m, mod = modelo(), moderacion_restringida()
        m0, mod0 = copy.deepcopy(m), copy.deepcopy(mod)
        self.store.registrar("s1", m, mod)
        self.assertEqual(m, m0)
        self.assertEqual(mod, mod0)


class TestDesbloqueo(unittest.TestCase):
    def setUp(self):
        self.ms = ModerationStore()

    def test_levantar_existente(self):
        self.ms.aplicar_restriccion("s1", 5)
        self.assertTrue(self.ms.levantar_restriccion("s1"))
        self.assertIsNone(self.ms.obtener_restriccion("s1"))

    def test_levantar_inexistente(self):
        self.assertFalse(self.ms.levantar_restriccion("nadie"))

    def test_levantar_dos_veces(self):
        self.ms.aplicar_restriccion("s1", 5)
        self.assertTrue(self.ms.levantar_restriccion("s1"))
        self.assertFalse(self.ms.levantar_restriccion("s1"))

    def test_restriccion_vencida_devuelve_false(self):
        self.ms.restricciones["s1"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.assertFalse(self.ms.levantar_restriccion("s1"))

    def test_conserva_contadores_y_otras_sesiones(self):
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_advertencia_vulgaridad("s1")
        self.ms.aplicar_restriccion("s1", 5)
        self.ms.aplicar_restriccion("s2", 5)
        self.assertTrue(self.ms.levantar_restriccion("s1"))
        self.assertEqual(self.ms.obtener_infracciones("s1"), 2)
        self.assertEqual(self.ms.obtener_advertencias_vulgaridad("s1"), 1)
        self.assertIsNotNone(self.ms.obtener_restriccion("s2"))


class TestModeracionOriginal(unittest.TestCase):
    """Registrar el incidente no altera la respuesta de moderación real."""

    def test_respuesta_sin_alteraciones(self):
        import api.moderation_service as svc

        original = svc.moderation_store
        svc.moderation_store = ModerationStore()
        try:
            resultado = modelo("OFG")
            for _ in range(2):  # 1ª: ADVERTENCIA, 2ª: RESTRINGIDO 1 min
                mod = evaluar_moderacion("s-real", resultado)
            copia = copy.deepcopy(mod)
            copia_modelo = copy.deepcopy(resultado)

            store = IncidentesStore()
            inc = store.registrar("s-real", resultado, mod)

            self.assertEqual(mod, copia)
            self.assertEqual(resultado, copia_modelo)
            self.assertEqual(mod["estado"], "RESTRINGIDO")
            self.assertEqual(inc.numero_infraccion, mod["infracciones"])
            self.assertEqual(inc.fecha_fin_restriccion.isoformat(), mod["fecha_fin"])

            # Con restricción activa, la sanción no se repite y no se registra.
            repetida = evaluar_moderacion("s-real", resultado)
            self.assertIsNone(store.registrar("s-real", resultado, repetida))
            self.assertEqual(len(store.historial("s-real")), 1)
        finally:
            svc.moderation_store = original


if __name__ == "__main__":
    unittest.main()
