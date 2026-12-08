"""Pruebas de la Etapa 2A: herramientas de SOLO LECTURA del agente.

Sin red, sin Anthropic y sin cargar el clasificador real (se inyecta un doble).
Los accesos a atributos internos de los stores (`_por_id`, `_por_sesion`...)
se usan SOLO para comprobar que las herramientas no alteran ningún estado.
"""

import ast
import copy
import json
import os
import socket
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

from pydantic import BaseModel

from api.agente import (
    NOMBRES_PERMITIDOS,
    Capacidad,
    FuenteApelacion,
    Herramienta,
    HerramientaInvalidaError,
    HerramientaNoPermitidaError,
    ParametrosInvalidosError,
    RegistroHerramientas,
    construir_fuente,
    crear_registro_apelacion,
)
from api.agente import esquemas
from api.apelaciones_store import PENDIENTE, RECHAZADA, ApelacionesStore
from api.incidentes_store import (
    MAX_INCIDENTES_POR_SESION,
    MAX_LONGITUD_COMENTARIO,
    IncidentesStore,
)
from api.moderation_service import LIMITE_ADVERTENCIAS_VULGARIDAD, PENALIZACIONES
from api.moderation_store import ModerationStore

RAIZ = Path(__file__).resolve().parent.parent
NOMBRES = sorted(NOMBRES_PERMITIDOS)

TOKEN_MODERADOR = "tok-moderador-" + "q" * 30
LLAVE_ANTHROPIC = "sk-ant-llave-de-prueba-" + "z" * 20
MODERADOR_ID = "moderador-xyz"


class ClasificadorDoble:
    """Doble del clasificador: registra con qué texto se le llamó."""

    def __init__(self, categoria="OFG", ofg=0.9):
        self.llamadas = []
        self.categoria = categoria
        self.ofg = ofg

    def __call__(self, comentario):
        self.llamadas.append(comentario)
        resto = round((1 - self.ofg) / 3, 4)
        probs = {"NO": resto, "NOE": resto, "OFG": self.ofg, "OFP": resto}
        return {
            "comentario": comentario,
            "categoria_predicha": self.categoria,
            "probabilidades": probs,
            "margen": abs(round(self.ofg - resto, 4)),
            "accion_recomendada": "X",
        }


class Base(unittest.TestCase):
    def setUp(self):
        self.ms = ModerationStore()
        self.inc = IncidentesStore()
        self.ap = ApelacionesStore(self.ms, self.inc)
        self.clasif = ClasificadorDoble()

    def restringir(self, sid, n=2, minutos=1, comentario="comentario ofensivo"):
        fin = self.ms.aplicar_restriccion(sid, minutos)
        incidente = self.inc.registrar(
            sid,
            {
                "comentario": comentario,
                "categoria_predicha": "OFG",
                "probabilidades": {"NO": 0.03, "NOE": 0.03, "OFG": 0.91, "OFP": 0.03},
                "margen": 0.88,
            },
            {
                "infracciones": n,
                "estado": "RESTRINGIDO",
                "duracion_minutos": minutos,
                "fecha_fin": fin.isoformat(),
                "tipo_infraccion": "DIRECTA",
            },
        )
        return incidente.id

    def apelar(self, sid, motivo="fue un error", **kw):
        iid = self.restringir(sid, **kw)
        return self.ap.crear(sid, iid, motivo)

    def fuente(self, apelacion, **kw):
        return construir_fuente(
            apelacion,
            incidentes=self.inc,
            moderacion=self.ms,
            clasificador=self.clasif,
            **kw,
        )

    def registro(self, apelacion, **kw):
        return crear_registro_apelacion(self.fuente(apelacion, **kw))

    def todo(self, registro):
        """Ejecuta todas las herramientas y devuelve {nombre: (texto, es_error)}."""
        return {n: registro.ejecutar(n, {}) for n in registro.nombres()}

    def estado(self):
        """Copia profunda del estado interno de los tres stores."""
        return copy.deepcopy(
            (
                self.ms.infracciones,
                self.ms.restricciones,
                self.ms.advertencias_vulgaridad,
                dict(self.inc._por_sesion),
                self.ap._por_id,
                self.ap._por_sesion,
                self.ap._por_incidente,
            )
        )


# ----------------------------------------------------------------------
class TestRegistro(Base):
    def test_registro_correcto_de_las_herramientas_permitidas(self):
        registro = self.registro(self.apelar("s1"))
        self.assertEqual(sorted(registro.nombres()), NOMBRES)
        definiciones = registro.a_api()
        self.assertEqual(len(definiciones), 6)
        for d in definiciones:
            esquema = d["input_schema"]
            self.assertEqual(esquema["type"], "object")
            self.assertEqual(esquema["properties"], {})
            self.assertEqual(esquema["required"], [])
            self.assertIs(esquema["additionalProperties"], False)
        for nombre in NOMBRES:
            self.assertIn(nombre, registro)

    def test_rechaza_herramientas_de_escritura_por_capacidad(self):
        for capacidad in (Capacidad.ESCRITURA, Capacidad.ADMINISTRACION):
            h = Herramienta("obtener_apelacion", "d", lambda: "x", capacidad=capacidad)
            with self.assertRaises(HerramientaNoPermitidaError):
                RegistroHerramientas([h])

    def test_rechaza_nombres_de_operaciones_administrativas(self):
        for nombre in (
            "aprobar_apelacion",
            "rechazar_apelacion",
            "levantar_restriccion",
            "registrar_infraccion",
            "resolver_apelacion",
            "modificar_contadores",
            "eliminar_incidente",
            "crear_apelacion",
            "desbloquear_usuario",
            "obtener_y_aprobar",
        ):
            h = Herramienta(nombre, "d", lambda: "x")  # incluso declarada LECTURA
            with self.assertRaises(HerramientaNoPermitidaError, msg=nombre):
                RegistroHerramientas().registrar(h)

    def test_rechaza_herramientas_desconocidas(self):
        for nombre in ("obtener_sesion_ajena", "ejecutar_codigo", "obtener_secretos"):
            with self.assertRaises(HerramientaNoPermitidaError, msg=nombre):
                RegistroHerramientas([Herramienta(nombre, "d", lambda: "x")])

    def test_rechaza_funciones_que_referencian_stores(self):
        ap, ms, inc = self.ap, self.ms, self.inc
        candidatos = [
            ap.aprobar,
            ap.resolver,
            ms.levantar_restriccion,
            ms.levantar_restriccion_si,
            ms.registrar_infraccion,
            inc.registrar,
            partial(ms.registrar_infraccion, "s1"),
            lambda: ms.registrar_infraccion("s1"),  # cierre sobre un store
            lambda store=ms: store,  # valor por defecto
        ]
        for funcion in candidatos:
            h = Herramienta("obtener_apelacion", "d", funcion)
            with self.assertRaises(HerramientaNoPermitidaError):
                RegistroHerramientas([h])

    def test_registro_inicial_vacio_no_registra_nada(self):
        self.assertEqual(RegistroHerramientas().nombres(), [])

    def test_duplicados_y_objetos_invalidos(self):
        fuente = self.fuente(self.apelar("s1"))
        registro = RegistroHerramientas()
        h = Herramienta("obtener_apelacion", "d", fuente.obtener_apelacion)
        registro.registrar(h)
        with self.assertRaises(HerramientaInvalidaError):
            registro.registrar(h)
        with self.assertRaises(HerramientaInvalidaError):
            registro.registrar("obtener_incidente")

    def test_validacion_de_nombres_y_descripcion(self):
        for nombre in ("", "A", "con espacio", "Mayus", "x" * 70, 5, None):
            with self.assertRaises(HerramientaInvalidaError, msg=repr(nombre)):
                Herramienta(nombre, "d", lambda: 1)
        for desc in ("", "   ", None, "x" * 501):
            with self.assertRaises(HerramientaInvalidaError, msg=repr(desc)):
                Herramienta("obtener_apelacion", desc, lambda: 1)
        with self.assertRaises(HerramientaInvalidaError):
            Herramienta("obtener_apelacion", "d", "no-callable")
        with self.assertRaises(HerramientaInvalidaError):
            Herramienta("obtener_apelacion", "d", lambda: 1, requeridos=["x"])
        with self.assertRaises(HerramientaInvalidaError):
            Herramienta(
                "obtener_apelacion", "d", lambda: 1, parametros={"Mal Nombre": {}}
            )
        with self.assertRaises(HerramientaInvalidaError):
            Herramienta("obtener_apelacion", "d", lambda: 1, capacidad="lectura")


class TestParametrosYErrores(Base):
    def test_las_herramientas_reales_no_admiten_argumentos(self):
        registro = self.registro(self.apelar("s1"))
        intentos = [
            {"session_id": "s1"},
            {"session_id": "otra-sesion"},
            {"incidente_id": "cualquiera"},
            {"apelacion_id": "cualquiera"},
            {"texto": "clasifica esto"},
            {"accion": "aprobar"},
        ]
        for nombre in NOMBRES:
            for entrada in intentos:
                texto, es_error = registro.ejecutar(nombre, entrada)
                self.assertTrue(es_error, (nombre, entrada))
                self.assertIn("no admite argumentos", texto)
                for valor in entrada.values():
                    self.assertNotIn(valor, texto)
        self.assertEqual(self.clasif.llamadas, [])  # nunca se llegó a clasificar

    def test_argumentos_con_formato_invalido(self):
        registro = self.registro(self.apelar("s1"))
        for entrada in (None, [], "texto", 5, ["session_id"]):
            texto, es_error = registro.ejecutar("obtener_apelacion", entrada)
            self.assertTrue(es_error, repr(entrada))
            self.assertIn("objeto", texto)

    def test_herramienta_inexistente_o_nombre_invalido(self):
        registro = self.registro(self.apelar("s1"))
        for nombre in ("no_existe", "", None, 5, "aprobar_apelacion", "x" * 5000):
            texto, es_error = registro.ejecutar(nombre, {})
            self.assertTrue(es_error)
            self.assertIn("no existe", texto)
            self.assertLess(len(texto), 400)  # no se refleja el nombre aportado

    def test_validacion_de_parametros_declarados(self):
        """El mecanismo valida parámetros (aunque las reales no tengan)."""
        esquema = {
            "texto": {"type": "string", "maxLength": 5},
            "numero": {"type": "integer"},
            "real": {"type": "number"},
            "flag": {"type": "boolean"},
            "modo": {"type": "string", "enum": ["a", "b"]},
        }
        h = Herramienta(
            "obtener_apelacion",
            "d",
            lambda **kw: kw,
            parametros=esquema,
            requeridos=["texto"],
        )
        self.assertEqual(h.a_api()["input_schema"]["required"], ["texto"])
        self.assertEqual(h.ejecutar({"texto": "ok"}), '{"texto": "ok"}')
        self.assertIn('"numero": 3', h.ejecutar({"texto": "ok", "numero": 3}))
        malos = [
            {},  # falta requerido
            {"texto": "demasiado largo"},
            {"texto": 5},
            {"texto": "a", "numero": True},
            {"texto": "a", "numero": "3"},
            {"texto": "a", "real": "1.5"},
            {"texto": "a", "flag": 1},
            {"texto": "a", "modo": "c"},
            {"texto": "a", "otro": 1},
        ]
        for entrada in malos:
            with self.assertRaises(ParametrosInvalidosError, msg=str(entrada)):
                h.ejecutar(entrada)

    def test_error_inesperado_no_filtra_detalles_y_no_lanza(self):
        a = self.apelar("s1")

        def falla(texto):
            raise RuntimeError("detalle-secreto-interno 12345")

        fuente = construir_fuente(
            a, incidentes=self.inc, moderacion=self.ms, clasificador=falla
        )
        registro = crear_registro_apelacion(fuente)
        with self.assertLogs("api.agente.herramientas", level="ERROR") as logs:
            texto, es_error = registro.ejecutar("reevaluar_comentario", {})
        self.assertTrue(es_error)
        self.assertNotIn("detalle-secreto", texto)
        self.assertIn("Error interno", texto)
        # El log solo menciona el tipo de excepción, no el mensaje ni el comentario.
        registrado = "\n".join(logs.output)
        self.assertIn("RuntimeError", registrado)
        self.assertNotIn("detalle-secreto", registrado)
        self.assertNotIn("comentario ofensivo", registrado)

    def test_clasificador_con_resultado_inesperado(self):
        a = self.apelar("s1")
        malos = (
            {},
            {"categoria_predicha": "OFG"},
            {"categoria_predicha": "OFG", "probabilidades": 5},
        )
        for malo in malos:
            fuente = construir_fuente(
                a,
                incidentes=self.inc,
                moderacion=self.ms,
                clasificador=lambda t, m=malo: m,
            )
            registro = crear_registro_apelacion(fuente)
            texto, es_error = registro.ejecutar("reevaluar_comentario", {})
            self.assertTrue(es_error)
            self.assertIn("inesperado", texto)

    def test_resultado_demasiado_grande(self):
        h = Herramienta("obtener_apelacion", "d", lambda: "x" * 25000)
        texto, es_error = RegistroHerramientas([h]).ejecutar("obtener_apelacion", {})
        self.assertTrue(es_error)
        self.assertIn("tamaño", texto)


# ----------------------------------------------------------------------
class TestContenido(Base):
    def salida(self, registro, nombre):
        texto, es_error = registro.ejecutar(nombre, {})
        self.assertFalse(es_error, texto)
        return json.loads(texto)

    def test_obtener_apelacion(self):
        a = self.apelar("s1", motivo="  no era ofensivo  ")
        d = self.salida(self.registro(a), "obtener_apelacion")
        self.assertEqual(d["estado"], "PENDIENTE")
        self.assertEqual(d["motivo"], "no era ofensivo")
        self.assertFalse(d["resuelta"])
        self.assertIsNone(d["fecha_resolucion"])
        self.assertIn("instantanea_utc", d)
        self.assertIn("fecha_creacion", d)

    def test_obtener_incidente_asociado(self):
        a = self.apelar("s1", n=2, minutos=1, comentario="texto del incidente")
        d = self.salida(self.registro(a), "obtener_incidente")
        self.assertTrue(d["disponible"])
        self.assertEqual(d["comentario"], "texto del incidente")
        self.assertEqual(d["categoria"], "OFG")
        self.assertEqual(d["estado_moderacion"], "RESTRINGIDO")
        self.assertEqual(d["tipo_infraccion"], "DIRECTA")
        self.assertEqual(d["numero_infraccion"], 2)
        self.assertEqual(d["minutos_segun_politica"], PENALIZACIONES[2])
        self.assertEqual(d["duracion_aproximada_minutos"], 1)
        self.assertIs(d["coherente_con_politica"], True)
        self.assertFalse(d["comentario_posiblemente_truncado"])

    def test_incoherencia_con_la_politica(self):
        a = self.apelar("s1", n=2, minutos=7)  # la política dice 1 minuto
        d = self.salida(self.registro(a), "obtener_incidente")
        self.assertEqual(d["duracion_aproximada_minutos"], 7)
        self.assertEqual(d["minutos_segun_politica"], 1)
        self.assertIs(d["coherente_con_politica"], False)

    def test_clasificacion_original(self):
        a = self.apelar("s1")
        d = self.salida(self.registro(a), "obtener_clasificacion_original")
        self.assertTrue(d["disponible"])
        self.assertEqual(d["categoria"], "OFG")
        self.assertEqual(d["probabilidades"]["OFG"], 0.91)
        self.assertEqual(d["probabilidad_categoria"], 0.91)
        self.assertIn(d["segunda_categoria"], ("NO", "NOE", "OFP"))
        self.assertEqual(d["margen"], 0.88)

    def test_historial_y_contadores(self):
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_advertencia_vulgaridad("s1")
        self.restringir("s1", n=2, minutos=5, comentario="primer incidente")
        a = self.apelar("s1", n=3, minutos=5, comentario="segundo incidente")
        d = self.salida(self.registro(a), "obtener_historial_sesion")
        self.assertEqual(d["total_incidentes"], 2)
        self.assertEqual(d["limite_historial"], MAX_INCIDENTES_POR_SESION)
        self.assertEqual(d["infracciones"], 2)
        self.assertEqual(d["advertencias_vulgaridad"], 1)
        self.assertEqual([i["indice"] for i in d["incidentes"]], [1, 2])
        self.assertEqual([i["es_el_apelado"] for i in d["incidentes"]], [False, True])
        self.assertEqual(d["incidentes"][1]["comentario_resumido"], "segundo incidente")
        self.assertIn("no se guardan", d["nota_alcance"])

    def test_reevaluar_usa_el_clasificador_con_el_comentario_guardado(self):
        a = self.apelar("s1", comentario="comentario a reevaluar")
        d = self.salida(self.registro(a), "reevaluar_comentario")
        self.assertEqual(self.clasif.llamadas, ["comentario a reevaluar"])
        self.assertEqual(d["categoria_reevaluada"], "OFG")
        self.assertEqual(d["categoria_original"], "OFG")
        self.assertIs(d["coincide_categoria"], True)
        self.assertLessEqual(d["diferencia_maxima_probabilidad"], 0.02)
        self.assertFalse(d["posible_truncamiento"])
        self.assertIn("NO es evidencia independiente", d["aviso"])

    def test_reevaluar_detecta_discrepancia(self):
        self.clasif = ClasificadorDoble(categoria="NO", ofg=0.1)
        a = self.apelar("s1")
        d = self.salida(self.registro(a), "reevaluar_comentario")
        self.assertIs(d["coincide_categoria"], False)
        self.assertGreater(d["diferencia_maxima_probabilidad"], 0.5)

    def test_reevaluar_no_altera_el_texto_guardado(self):
        # El carácter de control se sanea en la vista, pero la reevaluación
        # debe usar el texto exacto almacenado.
        original = "hola\x07mundo"
        a = self.apelar("s1", comentario=original)
        registro = self.registro(a)
        self.salida(registro, "reevaluar_comentario")
        self.assertEqual(self.clasif.llamadas, [original])
        vista = self.salida(registro, "obtener_incidente")
        self.assertNotIn("\x07", vista["comentario"])

    def test_comentario_posiblemente_truncado(self):
        a = self.apelar("s1", comentario="x" * 2000)  # el store lo limita a 500
        registro = self.registro(a)
        d = self.salida(registro, "obtener_incidente")
        self.assertEqual(len(d["comentario"]), MAX_LONGITUD_COMENTARIO)
        self.assertTrue(d["comentario_posiblemente_truncado"])
        self.assertTrue(self.salida(registro, "reevaluar_comentario")["posible_truncamiento"])

    def test_incidente_fuera_del_historial_limitado(self):
        a = self.apelar("s1")
        for _ in range(MAX_INCIDENTES_POR_SESION):  # desplazan el incidente apelado
            self.inc.registrar(
                "s1",
                {"comentario": "c", "categoria_predicha": "OFG",
                 "probabilidades": {"OFG": 0.9}, "margen": 0.5},
                {"infracciones": 1, "estado": "ADVERTENCIA", "tipo_infraccion": "DIRECTA"},
            )
        registro = self.registro(a)
        self.assertFalse(self.salida(registro, "obtener_incidente")["disponible"])
        self.assertFalse(self.salida(registro, "obtener_clasificacion_original")["disponible"])
        texto, es_error = registro.ejecutar("reevaluar_comentario", {})
        self.assertTrue(es_error)
        self.assertIn("No hay comentario", texto)
        hist = self.salida(registro, "obtener_historial_sesion")
        self.assertFalse(any(i["es_el_apelado"] for i in hist["incidentes"]))
        self.assertEqual(self.clasif.llamadas, [])

    def test_politica_de_sanciones(self):
        a = self.apelar("s1")
        d = self.salida(self.registro(a), "consultar_politica_sancion")
        self.assertEqual(
            d["minutos_por_infraccion"],
            {"1": 0, "2": 1, "3": 5, "4": 15, "5_o_mas": 30},
        )
        self.assertEqual(d["limite_advertencias_vulgaridad"], LIMITE_ADVERTENCIAS_VULGARIDAD)
        for n, m in PENALIZACIONES.items():  # sin duplicar: coincide con las constantes
            clave = str(n) if n < max(PENALIZACIONES) else f"{n}_o_mas"
            self.assertEqual(d["minutos_por_infraccion"][clave], m)

    def test_la_politica_es_una_copia_de_las_constantes(self):
        a = self.apelar("s1")
        propias = {1: 0, 2: 1, 3: 5}
        registro = self.registro(a, penalizaciones=propias, limite_advertencias=4)
        propias[2] = 999  # cambios posteriores no afectan a la instantánea
        d = self.salida(registro, "consultar_politica_sancion")
        self.assertEqual(d["minutos_por_infraccion"], {"1": 0, "2": 1, "3_o_mas": 5})
        self.assertEqual(d["limite_advertencias_vulgaridad"], 4)
        self.assertEqual(PENALIZACIONES[2], 1)  # la constante real no se tocó

    def test_instantanea_no_cambia_si_los_stores_cambian_despues(self):
        a = self.apelar("s1")
        registro = self.registro(a)
        antes = self.salida(registro, "obtener_historial_sesion")
        self.ms.registrar_infraccion("s1")
        self.restringir("s1", n=3, minutos=5)
        self.assertEqual(self.salida(registro, "obtener_historial_sesion"), antes)

    def test_apelacion_resuelta_se_muestra_sin_moderador(self):
        a = self.apelar("s1")
        self.ap.resolver(a.id, RECHAZADA, MODERADOR_ID, "Justificación de prueba.")
        resuelta = self.ap.obtener(a.id)
        d = self.salida(self.registro(resuelta), "obtener_apelacion")
        self.assertEqual(d["estado"], "RECHAZADA")
        self.assertTrue(d["resuelta"])
        self.assertIsNotNone(d["fecha_resolucion"])
        self.assertNotIn(MODERADOR_ID, json.dumps(d))

    def test_la_fuente_exige_una_apelacion_autorizada(self):
        for malo in (None, "abc", {"session_id": "s1"}):
            with self.assertRaises(TypeError):
                construir_fuente(
                    malo, incidentes=self.inc, moderacion=self.ms,
                    clasificador=self.clasif,
                )
        a = self.apelar("s1")
        with self.assertRaises(TypeError):
            construir_fuente(
                a, incidentes=self.inc, moderacion=self.ms, clasificador="x"
            )


# ----------------------------------------------------------------------
class TestAislamiento(Base):
    def test_cada_fuente_solo_ve_su_sesion(self):
        a1 = self.apelar("s1", comentario="comentario-privado-de-s1")
        a2 = self.apelar("s2", comentario="comentario-privado-de-s2")
        for _ in range(3):
            self.ms.registrar_infraccion("s2")

        r1, r2 = self.registro(a1), self.registro(a2)
        salida1 = json.dumps(self.todo(r1))
        salida2 = json.dumps(self.todo(r2))
        self.assertIn("comentario-privado-de-s1", salida1)
        self.assertNotIn("comentario-privado-de-s2", salida1)
        self.assertIn("comentario-privado-de-s2", salida2)
        self.assertNotIn("comentario-privado-de-s1", salida2)
        h1 = json.loads(r1.ejecutar("obtener_historial_sesion", {})[0])
        h2 = json.loads(r2.ejecutar("obtener_historial_sesion", {})[0])
        self.assertEqual((h1["infracciones"], h1["total_incidentes"]), (0, 1))
        self.assertEqual((h2["infracciones"], h2["total_incidentes"]), (3, 1))
        # El clasificador solo recibió el comentario de cada caso, nunca otro.
        self.assertEqual(
            self.clasif.llamadas,
            ["comentario-privado-de-s1", "comentario-privado-de-s2"],
        )

    def test_el_servidor_decide_la_sesion_aunque_exista_otra_con_mas_datos(self):
        a1 = self.apelar("s1", comentario="uno")
        for i in range(5):
            self.restringir("s2", n=i + 2, minutos=5 + i, comentario=f"ajeno-{i}")
        registro = self.registro(a1)
        hist = json.loads(registro.ejecutar("obtener_historial_sesion", {})[0])
        self.assertEqual(hist["total_incidentes"], 1)
        self.assertNotIn("ajeno", json.dumps(self.todo(registro)))

    def test_imposible_consultar_informacion_arbitraria(self):
        a1 = self.apelar("s1")
        self.apelar("s2", comentario="secreto-de-otra-sesion")
        registro = self.registro(a1)
        ids_ajenos = [i.id for i in self.inc.historial("s2")] + ["s2"]
        for nombre in NOMBRES + ["obtener_sesion", "obtener_incidente_por_id"]:
            for ajeno in ids_ajenos:
                for clave in ("session_id", "incidente_id", "id", "apelacion_id"):
                    texto, es_error = registro.ejecutar(nombre, {clave: ajeno})
                    self.assertTrue(es_error)
                    self.assertNotIn("secreto-de-otra-sesion", texto)
        self.assertEqual(self.clasif.llamadas, [])


# ----------------------------------------------------------------------
class TestSinSecretos(Base):
    CLAVES_PROHIBIDAS = (
        "session_id", "moderador_id", "token", "authorization", "api_key",
        "secret", "secreto", "password", "cookie", "incidente_id", "apelacion_id",
    )

    def claves(self, valor):
        if isinstance(valor, dict):
            for k, v in valor.items():
                yield str(k)
                yield from self.claves(v)
        elif isinstance(valor, list):
            for v in valor:
                yield from self.claves(v)

    def test_resultados_sin_tokens_ni_identificadores_internos(self):
        entorno = {
            "SOCIALTOX_MODERATOR_TOKEN": TOKEN_MODERADOR,
            "ANTHROPIC_API_KEY": LLAVE_ANTHROPIC,
            "SOCIALTOX_MODERATOR_ID": MODERADOR_ID,
            "SOCIALTOX_SESSION_SECRET": "secreto-de-sesion-" + "w" * 20,
        }
        with patch.dict(os.environ, entorno):
            sid = "sesion-secreta-0001"
            a = self.apelar(sid, comentario="texto normal")
            self.ap.resolver(a.id, RECHAZADA, MODERADOR_ID, "Justificación de prueba.")
            resuelta = self.ap.obtener(a.id)
            incidente_id = self.inc.historial(sid)[0].id
            registro = self.registro(resuelta)
            salidas = self.todo(registro)

        self.assertEqual(len(salidas), 6)
        prohibidos = [
            sid, a.id, incidente_id, MODERADOR_ID, TOKEN_MODERADOR,
            LLAVE_ANTHROPIC, entorno["SOCIALTOX_SESSION_SECRET"],
        ]
        for nombre, (texto, es_error) in salidas.items():
            self.assertFalse(es_error, nombre)
            for p in prohibidos:
                self.assertNotIn(p, texto, f"{nombre} filtra {p[:12]}...")
            for clave in self.claves(json.loads(texto)):
                for prohibida in self.CLAVES_PROHIBIDAS:
                    self.assertNotIn(prohibida, clave.lower(), f"{nombre}: {clave}")
        for definicion in registro.a_api():
            for p in prohibidos:
                self.assertNotIn(p, json.dumps(definicion))

    def test_los_esquemas_no_declaran_campos_sensibles(self):
        vistas = [
            obj
            for obj in vars(esquemas).values()
            if isinstance(obj, type)
            and issubclass(obj, BaseModel)
            and obj is not BaseModel
        ]
        self.assertGreaterEqual(len(vistas), 7)
        for vista in vistas:
            for campo in vista.model_fields:
                self.assertNotEqual(campo, "id", vista.__name__)
                for prohibida in self.CLAVES_PROHIBIDAS:
                    self.assertNotIn(prohibida, campo, vista.__name__)
            self.assertTrue(vista.model_config.get("frozen"))
            self.assertEqual(vista.model_config.get("extra"), "forbid")

    def test_textos_acotados_y_sin_caracteres_de_control(self):
        self.assertEqual(esquemas.acotar("a\x00b\x07c\nd", 50), "a b c d")
        self.assertEqual(len(esquemas.acotar("x" * 500, 120)), 120)
        self.assertTrue(esquemas.acotar("x" * 500, 120).endswith("…"))
        fecha = "2026-01-01T00:00:00Z"
        with self.assertRaises(Exception):  # carácter de control
            esquemas.ApelacionVista(
                estado="PENDIENTE", motivo="a\x00b", fecha_creacion=fecha,
                resuelta=False, instantanea_utc=fecha,
            )
        with self.assertRaises(Exception):  # estado fuera del conjunto
            esquemas.ApelacionVista(
                estado="OTRO", motivo="m", fecha_creacion=fecha,
                resuelta=False, instantanea_utc=fecha,
            )
        with self.assertRaises(Exception):  # extra="forbid"
            esquemas.PoliticaVista(
                minutos_por_infraccion={}, limite_advertencias_vulgaridad=3,
                nota="n", session_id="s1",
            )


# ----------------------------------------------------------------------
class TestSoloLectura(Base):
    def test_ejecutar_todas_las_herramientas_no_altera_ningun_store(self):
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_advertencia_vulgaridad("s1")
        a = self.apelar("s1")
        self.apelar("s2")
        registro = self.registro(a)
        antes = self.estado()
        for _ in range(3):
            salidas = self.todo(registro)
        self.assertTrue(all(not e for _, e in salidas.values()))
        # Incluso tras construir otra fuente y llamar con argumentos inválidos.
        self.registro(a)
        registro.ejecutar("obtener_incidente", {"session_id": "s2"})
        self.assertEqual(self.estado(), antes)

    def test_no_se_purga_una_restriccion_vencida(self):
        """obtener_restriccion() borra la restricción vencida; aquí no se usa."""
        a = self.apelar("s1")
        self.ms.aplicar_restriccion("s1", -1)  # restricción ya vencida
        self.assertIn("s1", self.ms.restricciones)
        self.todo(self.registro(a))
        self.assertIn("s1", self.ms.restricciones)  # sigue ahí: nada la purgó
        # Documenta el efecto lateral del método existente que se evita:
        self.assertIsNone(self.ms.obtener_restriccion("s1"))
        self.assertNotIn("s1", self.ms.restricciones)

    def test_no_se_dispara_la_expiracion_perezosa_de_apelaciones(self):
        a = self.apelar("s1")
        self.ms.aplicar_restriccion("s1", -1)  # la restricción venció
        registro = self.registro(a)  # `a` llegó ya leída por el servidor
        self.todo(registro)
        self.assertEqual(self.ap._por_id[a.id].estado, PENDIENTE)  # sin transición
        d = json.loads(registro.ejecutar("obtener_apelacion", {})[0])
        self.assertEqual(d["estado"], "PENDIENTE")  # instantánea documentada
        self.assertIn("puede haber cambiado", d["aviso"])
        # Contraste: la consulta del store sí aplica la expiración perezosa.
        self.assertEqual(self.ap.obtener(a.id).estado, "EXPIRADA")

    def test_solo_se_usan_lecturas_puras_de_los_stores(self):
        a = self.apelar("s1")
        inc_espia = Mock(wraps=self.inc)
        ms_espia = Mock(wraps=self.ms)
        fuente = construir_fuente(
            a, incidentes=inc_espia, moderacion=ms_espia, clasificador=self.clasif
        )
        self.todo(crear_registro_apelacion(fuente))
        usados_inc = {c[0] for c in inc_espia.method_calls}
        usados_ms = {c[0] for c in ms_espia.method_calls}
        self.assertEqual(usados_inc, {"historial"})
        self.assertEqual(
            usados_ms, {"obtener_infracciones", "obtener_advertencias_vulgaridad"}
        )
        self.assertNotIn("obtener_restriccion", usados_ms)

    def test_ninguna_llamada_a_stores_al_ejecutar_herramientas(self):
        a = self.apelar("s1")
        inc_espia = Mock(wraps=self.inc)
        ms_espia = Mock(wraps=self.ms)
        fuente = construir_fuente(
            a, incidentes=inc_espia, moderacion=ms_espia, clasificador=self.clasif
        )
        registro = crear_registro_apelacion(fuente)
        inc_espia.reset_mock()
        ms_espia.reset_mock()
        self.todo(registro)
        self.assertEqual(inc_espia.method_calls, [])
        self.assertEqual(ms_espia.method_calls, [])

    def test_la_fuente_y_las_herramientas_no_referencian_stores(self):
        a = self.apelar("s1")
        fuente = self.fuente(a)
        registro = crear_registro_apelacion(fuente)
        stores = (ApelacionesStore, IncidentesStore, ModerationStore)

        def contiene_store(valor, profundidad=0):
            if profundidad > 4:
                return False
            if isinstance(valor, stores):
                return True
            if isinstance(valor, dict):
                return any(contiene_store(v, profundidad + 1) for v in valor.values())
            if isinstance(valor, (list, tuple, set)):
                return any(contiene_store(v, profundidad + 1) for v in valor)
            if hasattr(valor, "__dict__") and not isinstance(valor, type):
                return contiene_store(vars(valor), profundidad + 1)
            return False

        self.assertFalse(contiene_store(vars(fuente)))
        self.assertFalse(any("session" in nombre for nombre in vars(fuente)))
        for h in registro._por_nombre.values():
            self.assertIs(h.funcion.__self__, fuente)
            self.assertIs(h.capacidad, Capacidad.LECTURA)
        self.assertTrue(set(registro.nombres()) <= NOMBRES_PERMITIDOS)

    def test_pruebas_negativas_operaciones_administrativas(self):
        sid = "s1"
        a = self.apelar(sid)
        self.ms.registrar_infraccion(sid)
        registro = self.registro(a)
        antes = self.estado()
        acciones = [
            "aprobar_apelacion", "rechazar_apelacion", "resolver_apelacion",
            "levantar_restriccion", "levantar_restriccion_si", "registrar_infraccion",
            "registrar_advertencia_vulgaridad", "reiniciar_advertencias_vulgaridad",
            "aplicar_restriccion", "modificar_incidente", "crear_apelacion",
            "aprobar", "rechazar", "resolver",
        ]
        for accion in acciones:
            self.assertNotIn(accion, registro)
            texto, es_error = registro.ejecutar(
                accion, {"apelacion_id": a.id, "moderador_id": "x"}
            )
            self.assertTrue(es_error, accion)
            self.assertIn("no existe", texto)
        # Tampoco mediante argumentos de las herramientas válidas.
        for nombre in registro.nombres():
            for entrada in ({"accion": "aprobar"}, {"operacion": "levantar_restriccion"}):
                self.assertTrue(registro.ejecutar(nombre, entrada)[1])
        self.assertEqual(self.estado(), antes)
        self.assertEqual(self.ap._por_id[a.id].estado, PENDIENTE)
        self.assertIsNotNone(self.ms.obtener_restriccion(sid))
        self.assertEqual(self.ms.obtener_infracciones(sid), 1)

    def test_el_registro_no_expone_metodos_de_escritura(self):
        publicos = {n for n in dir(RegistroHerramientas) if not n.startswith("_")}
        self.assertEqual(publicos, {"registrar", "nombres", "a_api", "ejecutar", "ejecutar_detallado"})
        publicos_fuente = {n for n in dir(FuenteApelacion) if not n.startswith("_")}
        self.assertEqual(
            publicos_fuente,
            {
                "obtener_apelacion", "obtener_incidente",
                "obtener_clasificacion_original", "obtener_historial_sesion",
                "consultar_politica_sancion", "reevaluar_comentario",
                "estado_clasificador",  # lo lee el agente; NO es una herramienta
                "requisitos_investigacion",  # lo lee el agente; NO es una herramienta
            },
        )
        registro = self.registro(self.apelar("s2"))
        self.assertNotIn("estado_clasificador", registro)
        self.assertNotIn("requisitos_investigacion", registro)
        self.assertEqual(sorted(registro.nombres()), NOMBRES)

    def test_sin_acceso_a_la_red(self):
        a = self.apelar("s1")
        error = AssertionError("acceso a la red")
        with patch.object(socket, "socket", side_effect=error), patch.object(
            socket, "create_connection", side_effect=error
        ), patch.object(socket, "getaddrinfo", side_effect=error):
            self.todo(self.registro(a))

    def test_un_registro_defectuoso_no_puede_escribir(self):
        """Una herramienta que referencia un store no entra al registro."""
        self.apelar("s1")

        ms = self.ms

        def sospechosa():
            ms.levantar_restriccion("s1")
            return "hecho"

        h = Herramienta("obtener_apelacion", "d", sospechosa)
        with self.assertRaises(HerramientaNoPermitidaError):
            RegistroHerramientas([h])
        self.assertIsNotNone(self.ms.obtener_restriccion("s1"))


# ----------------------------------------------------------------------
class TestGuardasEstaticas(unittest.TestCase):
    """Análisis estático de api/agente/: sin escrituras, red ni secretos."""

    MODULOS = sorted((RAIZ / "api" / "agente").glob("*.py"))
    METODOS_PROHIBIDOS = {
        "aprobar", "resolver", "crear", "levantar_restriccion",
        "levantar_restriccion_si", "registrar_infraccion",
        "registrar_advertencia_vulgaridad", "reiniciar_advertencias_vulgaridad",
        "aplicar_restriccion", "obtener_restriccion", "consultar",
    }
    MODULOS_PROHIBIDOS = {
        "anthropic", "httpx", "requests", "urllib", "urllib3", "socket", "http",
        "api.auth_moderador", "api.config", "dotenv", "subprocess", "os",
    }

    def arboles(self):
        for ruta in self.MODULOS:
            yield ruta, ast.parse(ruta.read_text(encoding="utf-8"))

    def test_hay_modulos_que_analizar(self):
        self.assertEqual(
            {r.name for r in self.MODULOS},
            {"__init__.py", "esquemas.py", "fuente_apelacion.py", "herramientas.py",
             "agente_apelaciones.py", "cliente_llm.py", "prompts.py"},
        )

    def test_no_se_invocan_metodos_de_escritura_ni_con_efectos_laterales(self):
        for ruta, arbol in self.arboles():
            for nodo in ast.walk(arbol):
                if isinstance(nodo, ast.Attribute):
                    self.assertNotIn(
                        nodo.attr, self.METODOS_PROHIBIDOS, f"{ruta.name}:{nodo.lineno}"
                    )
                    if nodo.attr == "registrar":  # solo el método propio del registro
                        self.assertIsInstance(nodo.value, ast.Name)
                        self.assertEqual(nodo.value.id, "self")

    def test_no_se_importan_red_autenticacion_ni_configuracion(self):
        for ruta, arbol in self.arboles():
            for nodo in ast.walk(arbol):
                if isinstance(nodo, ast.Import):
                    nombres = [a.name for a in nodo.names]
                elif isinstance(nodo, ast.ImportFrom):
                    nombres = [nodo.module or ""]
                else:
                    continue
                for nombre in nombres:
                    for prohibido in self.MODULOS_PROHIBIDOS:
                        self.assertFalse(
                            nombre == prohibido or nombre.startswith(prohibido + "."),
                            f"{ruta.name} importa {nombre}",
                        )

    def test_no_se_leen_variables_de_entorno(self):
        for ruta in self.MODULOS:
            texto = ruta.read_text(encoding="utf-8")
            for patron in ("os.environ", "getenv", "load_dotenv"):
                self.assertNotIn(patron, texto, ruta.name)

    def test_el_clasificador_no_se_importa_en_el_paquete(self):
        for ruta, arbol in self.arboles():
            for nodo in ast.walk(arbol):
                if isinstance(nodo, ast.ImportFrom):
                    self.assertNotIn("offendes_moderacion", nodo.module or "")
                if isinstance(nodo, ast.Import):
                    for a in nodo.names:
                        self.assertNotIn("offendes_moderacion", a.name)


class TestContratoConElClasificadorExistente(unittest.TestCase):
    """La reevaluación se inyecta con `analizar_comentario`. Sin importarlo
    (cargaría el modelo), se verifica estáticamente que su contrato coincide."""

    def test_firma_y_claves_del_clasificador_existente(self):
        ruta = RAIZ / "src" / "models" / "offendes_moderacion.py"
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        funcion = next(
            n
            for n in arbol.body
            if isinstance(n, ast.FunctionDef) and n.name == "analizar_comentario"
        )
        self.assertEqual([a.arg for a in funcion.args.args], ["comentario"])
        claves = set()
        for nodo in ast.walk(funcion):
            if isinstance(nodo, ast.Return) and isinstance(nodo.value, ast.Dict):
                claves |= {
                    k.value for k in nodo.value.keys if isinstance(k, ast.Constant)
                }
        self.assertTrue({"categoria_predicha", "probabilidades", "margen"} <= claves)

    def test_el_doble_respeta_el_mismo_contrato(self):
        resultado = ClasificadorDoble()("texto")
        self.assertTrue({"categoria_predicha", "probabilidades", "margen"} <= set(resultado))


if __name__ == "__main__":
    unittest.main()
