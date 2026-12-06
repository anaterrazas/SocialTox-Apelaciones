import os
import unittest
from unittest.mock import patch

from api import config


def entorno(**valores):
    """Entorno controlado: quita las variables de SocialTOX y aplica `valores`."""
    parche = patch.dict(os.environ)
    parche.start()
    for nombre in (
        config.VAR_SESSION_SECRET,
        config.VAR_MODERATOR_TOKEN,
        config.VAR_MODERATOR_ID,
    ):
        os.environ.pop(nombre, None)
    os.environ.update(valores)
    return parche


class TestConfig(unittest.TestCase):
    def tearDown(self):
        patch.stopall()

    def test_secreto_de_sesion_ausente_vacio_o_placeholder(self):
        for valor in (None, "", "   ", "cambia-este-secreto-de-sesion"):
            datos = {} if valor is None else {config.VAR_SESSION_SECRET: valor}
            entorno(**datos)
            with self.assertRaises(config.ConfiguracionError) as ctx:
                config.obtener_session_secret()
            self.assertIn(config.VAR_SESSION_SECRET, str(ctx.exception))
            self.assertNotIn("cambia-este", str(ctx.exception))
            patch.stopall()

    def test_secreto_de_sesion_valido(self):
        valido = "un-secreto-real-" + "x" * 20
        entorno(**{config.VAR_SESSION_SECRET: f"  {valido}  "})
        self.assertEqual(config.obtener_session_secret(), valido)

    def test_token_invalido_devuelve_none(self):
        invalidos = (
            None,
            "",
            "   ",
            "cambia-este-token-del-moderador",
            "a" * 31,  # demasiado corto
        )
        for valor in invalidos:
            datos = {} if valor is None else {config.VAR_MODERATOR_TOKEN: valor}
            entorno(**datos)
            self.assertIsNone(config.obtener_token_moderador())
            patch.stopall()

    def test_token_valido(self):
        entorno(**{config.VAR_MODERATOR_TOKEN: "a" * 32})
        self.assertEqual(config.obtener_token_moderador(), "a" * 32)

    def test_moderador_id(self):
        for valor, esperado in (
            (None, None),
            ("", None),
            ("  ", None),
            ("x" * 101, None),
            (" mod-1 ", "mod-1"),
        ):
            datos = {} if valor is None else {config.VAR_MODERATOR_ID: valor}
            entorno(**datos)
            self.assertEqual(config.obtener_moderador_id(), esperado)
            patch.stopall()

    def test_sin_valores_por_defecto(self):
        entorno()
        with self.assertRaises(config.ConfiguracionError):
            config.obtener_session_secret()
        self.assertIsNone(config.obtener_token_moderador())
        self.assertIsNone(config.obtener_moderador_id())


class TestEndurecimiento(unittest.TestCase):
    def tearDown(self):
        patch.stopall()

    def secreto(self, valor):
        entorno(**{config.VAR_SESSION_SECRET: valor})
        try:
            return config.obtener_session_secret()
        except config.ConfiguracionError as error:
            return error
        finally:
            patch.stopall()

    def token(self, valor):
        entorno(**{config.VAR_MODERATOR_TOKEN: valor})
        try:
            return config.obtener_token_moderador()
        finally:
            patch.stopall()

    def test_secreto_de_sesion_longitud(self):
        self.assertIsInstance(
            self.secreto("a" * 31), config.ConfiguracionError
        )
        self.assertEqual(self.secreto("a" * 32), "a" * 32)
        self.assertEqual(self.secreto("a" * 64), "a" * 64)

    def test_token_longitud(self):
        self.assertIsNone(self.token("a" * 31))
        self.assertEqual(self.token("a" * 32), "a" * 32)

    def test_prefijo_placeholder_minusculas_mayusculas_y_espacios(self):
        variantes = (
            "cambia-este-" + "x" * 30,
            "CAMBIA-ESTE-" + "x" * 30,
            "Cambia-Este-" + "x" * 30,
            "   cambia-este-" + "x" * 30 + "   ",
            "	CAMBIA-ESTE-" + "x" * 30,
            "cambia-este-secreto-de-sesion",
            "cambia-este-token-del-moderador-xx",
        )
        for valor in variantes:
            resultado = self.secreto(valor)
            self.assertIsInstance(resultado, config.ConfiguracionError, valor)
            self.assertNotIn(valor.strip(), str(resultado))
            self.assertIsNone(self.token(valor), valor)

    def test_valores_validos_sin_el_prefijo(self):
        for valor in (
            "otro-secreto-" + "x" * 30,
            "x" * 40 + "cambia-este-",  # el prefijo solo cuenta al inicio
            "Un secreto con espacios internos y suficiente longitud",
        ):
            self.assertEqual(self.secreto(valor), valor.strip())
            self.assertEqual(self.token(valor), valor.strip())

    def test_mensaje_no_incluye_el_valor(self):
        valor = "x" * 31  # demasiado corto
        resultado = self.secreto(valor)
        self.assertIsInstance(resultado, config.ConfiguracionError)
        self.assertNotIn(valor, str(resultado))

    def test_moderador_id_vacio_o_solo_espacios(self):
        for valor in ("", " ", "   ", "	", " 	 "):
            entorno(**{config.VAR_MODERATOR_ID: valor})
            self.assertIsNone(config.obtener_moderador_id(), repr(valor))
            patch.stopall()

    def test_moderador_id_sin_valor_predeterminado(self):
        entorno()
        self.assertIsNone(config.obtener_moderador_id())


if __name__ == "__main__":
    unittest.main()
