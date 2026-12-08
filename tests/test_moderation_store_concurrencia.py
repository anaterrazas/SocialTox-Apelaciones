"""Pruebas de sincronización de ModerationStore."""

import threading
import unittest
from threading import RLock

from api.moderation_store import ModerationStore

HILOS = 16
ITERACIONES = 500


def correr(objetivo):
    hilos = [threading.Thread(target=objetivo) for _ in range(HILOS)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(timeout=30)
        assert not h.is_alive(), "posible bloqueo (deadlock)"


class TestConcurrencia(unittest.TestCase):
    def test_usa_rlock(self):
        self.assertIsInstance(ModerationStore()._lock, type(RLock()))

    def test_infracciones_sin_perdidas(self):
        ms = ModerationStore()
        correr(lambda: [ms.registrar_infraccion("s") for _ in range(ITERACIONES)])
        self.assertEqual(ms.obtener_infracciones("s"), HILOS * ITERACIONES)

    def test_advertencias_sin_perdidas(self):
        ms = ModerationStore()
        correr(lambda: [ms.registrar_advertencia_vulgaridad("s") for _ in range(ITERACIONES)])
        self.assertEqual(ms.obtener_advertencias_vulgaridad("s"), HILOS * ITERACIONES)

    def test_mezcla_de_operaciones_sin_errores(self):
        ms = ModerationStore()
        errores = []

        def trabajo():
            try:
                for _ in range(ITERACIONES):
                    ms.aplicar_restriccion("s", 5)
                    ms.obtener_restriccion("s")
                    ms.levantar_restriccion("s")
                    ms.registrar_infraccion("s")
            except Exception as e:  # p. ej. KeyError por carrera
                errores.append(e)

        correr(trabajo)
        self.assertEqual(errores, [])
        self.assertEqual(ms.obtener_infracciones("s"), HILOS * ITERACIONES)

    def test_levantar_no_toca_contadores(self):
        ms = ModerationStore()
        ms.registrar_infraccion("s")
        ms.registrar_advertencia_vulgaridad("s")
        ms.aplicar_restriccion("s", 5)
        self.assertTrue(ms.levantar_restriccion("s"))
        self.assertEqual(ms.obtener_infracciones("s"), 1)
        self.assertEqual(ms.obtener_advertencias_vulgaridad("s"), 1)


if __name__ == "__main__":
    unittest.main()
