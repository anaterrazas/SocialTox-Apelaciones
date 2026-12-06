"""Se ejecuta al final de la suite: ninguna prueba intentó conectarse a
Internet ni resolver nombres externos (``tests/__init__.py`` los bloquea y
registra cada intento)."""

import unittest

from tests import INTENTOS_DE_RED_BLOQUEADOS


class TestSinRed(unittest.TestCase):
    def test_ninguna_prueba_intento_salir_a_internet(self):
        self.assertEqual(INTENTOS_DE_RED_BLOQUEADOS, [])


if __name__ == "__main__":
    unittest.main()
