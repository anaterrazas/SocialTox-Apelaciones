"""Cupos globales del agente configurables (por hora y por día).

Locales y deterministas: sin red ni Anthropic (cliente simulado). Cada prueba
fija o elimina las variables en os.environ con patch.dict, así no dependen de
lo que haya en .env ni en el entorno del sistema.
"""

import logging
import os
import unittest
from unittest.mock import MagicMock, patch

import api.servicio_agente as servicio_agente
from api.agente import ClienteLLMSimulado
from api.analisis_store import (
    LIMITE_POR_APELACION,
    LIMITE_POR_HORA,
    MAX_POR_APELACION_DEFECTO,
    MAX_POR_DIA_DEFECTO,
    MAX_POR_HORA_DEFECTO,
    AnalisisStore,
    LimiteAnalisisError,
)
from api.config import (
    MAX_ANALISIS_POR_DIA_DEFECTO,
    MAX_ANALISIS_POR_HORA_DEFECTO,
    VAR_AGENTE_MAX_POR_DIA,
    VAR_AGENTE_MAX_POR_HORA,
    ConfiguracionError,
    cargar_limites_analisis,
)

VARIABLES = (VAR_AGENTE_MAX_POR_HORA, VAR_AGENTE_MAX_POR_DIA)


def entorno(**valores):
    """patch.dict que elimina ambas variables y fija solo las indicadas."""
    parche = patch.dict(os.environ)
    parche.start()
    for nombre in VARIABLES:
        os.environ.pop(nombre, None)
    os.environ.update(valores)
    return parche


class ConEntorno(unittest.TestCase):
    def usar(self, **valores):
        self.addCleanup(entorno(**valores).stop)


# ====================================================================== config
class TestLecturaDeConfiguracion(ConEntorno):
    def test_1_predeterminados_3_por_hora_y_10_por_dia(self):
        self.usar()
        limites = cargar_limites_analisis()
        self.assertEqual((limites.max_por_hora, limites.max_por_dia), (3, 10))
        self.assertEqual((MAX_ANALISIS_POR_HORA_DEFECTO, MAX_ANALISIS_POR_DIA_DEFECTO), (3, 10))

    def test_vacio_o_solo_espacios_usa_el_predeterminado(self):
        self.usar(**{VAR_AGENTE_MAX_POR_HORA: "", VAR_AGENTE_MAX_POR_DIA: "   "})
        limites = cargar_limites_analisis()
        self.assertEqual((limites.max_por_hora, limites.max_por_dia), (3, 10))

    def test_2_valores_personalizados(self):
        self.usar(**{VAR_AGENTE_MAX_POR_HORA: "10", VAR_AGENTE_MAX_POR_DIA: " 20 "})
        limites = cargar_limites_analisis()
        self.assertEqual((limites.max_por_hora, limites.max_por_dia), (10, 20))

    def test_2_limites_del_rango_aceptados(self):
        for hora, dia in (("1", "1"), ("100", "500")):
            with self.subTest(hora=hora, dia=dia):
                self.usar(**{VAR_AGENTE_MAX_POR_HORA: hora, VAR_AGENTE_MAX_POR_DIA: dia})
                limites = cargar_limites_analisis()
                self.assertEqual((limites.max_por_hora, limites.max_por_dia), (int(hora), int(dia)))

    def test_3_rechaza_valores_bajo_el_minimo(self):
        for variable in VARIABLES:
            for valor in ("0", "-1"):
                with self.subTest(variable=variable, valor=valor):
                    self.usar(**{variable: valor})
                    with self.assertRaises(ConfiguracionError) as ctx:
                        cargar_limites_analisis()
                    self.assertIn(variable, str(ctx.exception))

    def test_4_rechaza_valores_sobre_el_maximo(self):
        for variable, valor in ((VAR_AGENTE_MAX_POR_HORA, "101"), (VAR_AGENTE_MAX_POR_DIA, "501")):
            with self.subTest(variable=variable):
                self.usar(**{variable: valor})
                with self.assertRaises(ConfiguracionError) as ctx:
                    cargar_limites_analisis()
                self.assertIn(variable, str(ctx.exception))
                self.assertNotIn(valor, str(ctx.exception))  # no se repite el valor

    def test_rechaza_valores_no_enteros(self):
        for valor in ("abc", "2.5", "1e3"):
            with self.subTest(valor=valor):
                self.usar(**{VAR_AGENTE_MAX_POR_HORA: valor})
                with self.assertRaises(ConfiguracionError):
                    cargar_limites_analisis()


# ====================================================================== instalación
class TestInstalacion(ConEntorno):
    def setUp(self):
        # instalar_servicio_agente reemplaza el servicio global: se restaura.
        anterior = servicio_agente._servicio
        self.addCleanup(setattr, servicio_agente, "_servicio", anterior)

    def instalar(self, cliente=None):
        return servicio_agente.instalar_servicio_agente(clasificador=lambda texto: {}, cliente=cliente)

    def test_5_construye_analisis_store_con_los_valores_configurados(self):
        self.usar(**{VAR_AGENTE_MAX_POR_HORA: "10", VAR_AGENTE_MAX_POR_DIA: "20"})
        llamadas = []

        class Espia(AnalisisStore):  # subclase: ServicioAgente sigue validando el tipo
            def __init__(self, **kwargs):
                llamadas.append(kwargs)
                super().__init__(**kwargs)

        with patch.object(servicio_agente, "AnalisisStore", Espia):
            servicio = self.instalar()
        self.assertEqual(llamadas, [{"max_por_hora": 10, "max_por_dia": 20}])
        self.assertIsInstance(servicio.analisis, Espia)
        self.assertIs(servicio_agente.servicio_agente_global(), servicio)
        self.assertEqual(servicio.analisis._max_por_hora, 10)
        self.assertEqual(servicio.analisis._max_por_dia, 20)

    def test_5_el_cupo_configurado_es_el_que_se_aplica_al_reclamar(self):
        self.usar(**{VAR_AGENTE_MAX_POR_HORA: "5", VAR_AGENTE_MAX_POR_DIA: "20"})
        store = self.instalar().analisis
        for i in range(5):  # con el predeterminado (3) el 4.º ya fallaría
            self.assertTrue(store.reclamar(f"ap-{i}").iniciado)
        with self.assertRaises(LimiteAnalisisError) as ctx:
            store.reclamar("ap-5")
        self.assertEqual(ctx.exception.limite, LIMITE_POR_HORA)

    def test_5_el_agente_reclama_en_ese_mismo_almacen(self):
        self.usar(**{VAR_AGENTE_MAX_POR_HORA: "10", VAR_AGENTE_MAX_POR_DIA: "20"})
        servicio = self.instalar(cliente=ClienteLLMSimulado([]))
        apelacion = MagicMock(id="ap-1")
        with patch.object(servicio_agente, "AgenteApelaciones") as agente:
            servicio.atender(apelacion, "", moderador_id="mod-1")
        self.assertIs(agente.call_args.kwargs["analisis_store"], servicio.analisis)
        self.assertEqual(servicio.analisis._max_por_hora, 10)

    def test_sin_variables_usa_3_y_10(self):
        self.usar()
        store = self.instalar().analisis
        self.assertEqual((store._max_por_hora, store._max_por_dia), (3, 10))

    def test_configuracion_invalida_avisa_sin_el_valor_y_usa_los_predeterminados(self):
        self.usar(**{VAR_AGENTE_MAX_POR_HORA: "9999", VAR_AGENTE_MAX_POR_DIA: "20"})
        with self.assertLogs("api.servicio_agente", level=logging.WARNING) as logs:
            store = self.instalar().analisis
        self.assertEqual((store._max_por_hora, store._max_por_dia), (3, 10))  # nunca se relaja
        self.assertNotIn("9999", "\n".join(logs.output))

    def test_7_el_cupo_por_apelacion_sigue_siendo_2(self):
        self.usar(**{VAR_AGENTE_MAX_POR_HORA: "100", VAR_AGENTE_MAX_POR_DIA: "500"})
        store = self.instalar().analisis
        self.assertEqual(store._max_por_apelacion, 2)
        for _ in range(2):
            reclamo = store.reclamar("ap-unica", reanalizar=True)
            store.fallar(reclamo.analisis.id)
        with self.assertRaises(LimiteAnalisisError) as ctx:
            store.reclamar("ap-unica", reanalizar=True)
        self.assertEqual(ctx.exception.limite, LIMITE_POR_APELACION)


# ====================================================================== AnalisisStore intacto
class TestAnalisisStoreSinCambios(unittest.TestCase):
    def test_6_predeterminados_del_almacen_siguen_siendo_3_y_10(self):
        self.assertEqual((MAX_POR_HORA_DEFECTO, MAX_POR_DIA_DEFECTO), (3, 10))
        store = AnalisisStore()
        self.assertEqual((store._max_por_hora, store._max_por_dia), (3, 10))
        for i in range(3):
            store.reclamar(f"ap-{i}")
        with self.assertRaises(LimiteAnalisisError) as ctx:
            store.reclamar("ap-3")
        self.assertEqual(ctx.exception.limite, LIMITE_POR_HORA)

    def test_7_predeterminado_por_apelacion_sigue_siendo_2(self):
        self.assertEqual(MAX_POR_APELACION_DEFECTO, 2)
        self.assertEqual(AnalisisStore()._max_por_apelacion, 2)


if __name__ == "__main__":
    unittest.main()
