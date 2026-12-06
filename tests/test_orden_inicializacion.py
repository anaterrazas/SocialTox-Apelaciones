"""El secreto de sesión se valida ANTES de importar el clasificador.

Cada comprobación corre en un intérprete nuevo (subprocess): no depende del
estado previo de sys.modules ni de otras pruebas. Un buscador de importación
intercepta `src.models.offendes_moderacion` (nunca se carga el modelo real) y
registra si fue pedido y si `api.main` ya tenía SESSION_SECRET en ese momento.
"""

import json
import os
import subprocess
import sys
import unittest

from api.config import RAIZ

CODIGO = r"""
import importlib.abc, importlib.util, json, sys, types

registro = []

class Interceptor(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, nombre, ruta, destino=None):
        if nombre == "src.models.offendes_moderacion":
            principal = sys.modules.get("api.main")
            registro.append(
                {"secreto_ya_definido": hasattr(principal, "SESSION_SECRET")}
            )
            return importlib.util.spec_from_loader(nombre, self)
    def create_module(self, spec):
        modulo = types.ModuleType(spec.name)
        modulo.analizar_comentario = lambda comentario: {}
        return modulo
    def exec_module(self, modulo):
        pass

sys.meta_path.insert(0, Interceptor())
resultado = {"error": None}
try:
    import api.main
    resultado["importado"] = True
except Exception as error:
    resultado["error"] = type(error).__name__
    resultado["mensaje"] = str(error)
resultado["importaciones_del_clasificador"] = registro
print("RESULTADO=" + json.dumps(resultado))
"""


def ejecutar(**entorno):
    env = dict(os.environ)
    for nombre in ("SOCIALTOX_SESSION_SECRET",):
        env.pop(nombre, None)
    env.update(entorno)
    proceso = subprocess.run(
        [sys.executable, "-c", CODIGO],
        cwd=str(RAIZ),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    for linea in proceso.stdout.splitlines():
        if linea.startswith("RESULTADO="):
            return json.loads(linea[len("RESULTADO="):])
    raise AssertionError(proceso.stdout + proceso.stderr)


class TestOrdenInicializacion(unittest.TestCase):
    def test_sin_secreto_no_se_importa_el_clasificador(self):
        # Definida pero vacía: tiene prioridad sobre cualquier .env local.
        for valor in ("", "corto", "cambia-este-" + "x" * 30):
            r = ejecutar(SOCIALTOX_SESSION_SECRET=valor)
            self.assertEqual(r["error"], "ConfiguracionError", valor)
            self.assertEqual(r["importaciones_del_clasificador"], [], valor)
            if valor:
                self.assertNotIn(valor, r["mensaje"])

    def test_con_secreto_valido_se_valida_antes_de_importar(self):
        r = ejecutar(
            SOCIALTOX_SESSION_SECRET="secreto-valido-" + "x" * 30,
            SOCIALTOX_MODERATOR_TOKEN="",
        )
        self.assertIsNone(r["error"])
        self.assertTrue(r["importado"])
        # El clasificador se importó exactamente una vez, y cuando
        # SESSION_SECRET ya estaba definido en api.main.
        self.assertEqual(
            r["importaciones_del_clasificador"],
            [{"secreto_ya_definido": True}],
        )


if __name__ == "__main__":
    unittest.main()
