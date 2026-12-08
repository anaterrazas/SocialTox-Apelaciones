"""Borrador de justificación sugerida por el agente (visible para el usuario
si el moderador lo usa): breve, en lenguaje claro y sin detalles técnicos.

Sin red ni Anthropic: el filtro del servidor es determinista y la ruta se
prueba con ClienteLLMSimulado.
"""

import re
import unittest

from api.agente.cliente_llm import respuesta_final
from api.agente.prompts import PROMPT_SISTEMA
from api.auditoria_apelaciones import (
    MAX_SUGERENCIA_CARACTERES,
    MAX_SUGERENCIA_FRASES,
    SUGERENCIA_GENERICA,
    RegistroAuditoria,
    dto_recomendacion,
    redactar_justificacion_sugerida,
)
from tests import test_resolucion_apelaciones as _resolucion
from tests.test_resolucion_apelaciones import Base, ev, turno_completo


def setUpModule():
    # Importa api.main con el entorno de prueba (como test_resolucion_apelaciones).
    _resolucion.setUpModule()

TECNICO = re.compile(
    r"\d|%|probabilidad|margen|clasificador|reevalu|categor|OFG|OFP|NOE|obs_|"
    r"infracciones|historial|pol[ií]tica|herramienta|modelo|agente|m[ée]trica",
    re.IGNORECASE,
)

FUNDAMENTOS_TECNICOS = (
    "El comentario era una cita textual de una canción. "
    "La probabilidad OFG del clasificador es 0.91 con un margen de 0.88. "
    "No iba dirigido a ninguna persona concreta. "
    "El usuario tiene 3 infracciones anteriores según el historial. "
    "La política de sanciones fija 5 minutos para la segunda infracción. "
    "Según obs_3, la reevaluación coincide con la categoría original."
)


class TestFiltro(unittest.TestCase):
    def test_conserva_solo_las_frases_claras(self):
        borrador = redactar_justificacion_sugerida(FUNDAMENTOS_TECNICOS, "APROBAR")
        self.assertEqual(
            borrador,
            "El comentario era una cita textual de una canción. "
            "No iba dirigido a ninguna persona concreta.",
        )
        self.assertIsNone(TECNICO.search(borrador))

    def test_sin_metricas_ni_detalles_internos_en_ningun_caso(self):
        casos = [
            "Probabilidad de 91 %.", "Margen bajo (0,12).", "El clasificador lo marcó como OFG.",
            "Es su segunda infracción: tiene 2 infracciones previas.", "Ver obs_2 y obs_3.",
            "Según la política interna, corresponde mantenerla.", "La IA considera que es ofensivo.",
            "El modelo detectó lenguaje ofensivo.", "Razonamiento interno: dudoso.",
            "La métrica de confianza supera el umbral.", "Su historial muestra reincidencia.",
        ]
        for frase in casos:
            for decision in ("APROBAR", "RECHAZAR"):
                borrador = redactar_justificacion_sugerida(frase, decision)
                self.assertEqual(borrador, SUGERENCIA_GENERICA[decision], frase)
                self.assertIsNone(TECNICO.search(borrador), frase)

    def test_borrador_generico_fiel_a_la_decision_y_sin_tecnicismos(self):
        for decision, texto in SUGERENCIA_GENERICA.items():
            self.assertIsNone(TECNICO.search(texto), decision)
            self.assertLessEqual(len(texto), MAX_SUGERENCIA_CARACTERES)
        self.assertIn("se levanta", SUGERENCIA_GENERICA["APROBAR"])
        self.assertIn("se mantiene", SUGERENCIA_GENERICA["RECHAZAR"])

    def test_breve(self):
        largo = " ".join(f"Frase clara número {chr(97 + i)} sobre el caso." for i in range(10))
        largo = largo.replace("número ", "")
        borrador = redactar_justificacion_sugerida(largo, "RECHAZAR")
        self.assertLessEqual(len(re.findall(r"[.!?]", borrador)), MAX_SUGERENCIA_FRASES)
        self.assertLessEqual(len(borrador), MAX_SUGERENCIA_CARACTERES)
        muy_larga = "Explicación " + "muy " * 200 + "larga."
        self.assertEqual(redactar_justificacion_sugerida(muy_larga, "RECHAZAR"),
                         SUGERENCIA_GENERICA["RECHAZAR"])

    def test_insuficiente_o_sin_decision_no_genera_borrador(self):
        for decision in ("INSUFICIENTE", None, "OTRA"):
            self.assertEqual(redactar_justificacion_sugerida("No hay datos claros.", decision), "")

    def test_entradas_vacias_o_no_texto(self):
        for valor in (None, "", "   ", 123, ["x"]):
            self.assertEqual(redactar_justificacion_sugerida(valor, "APROBAR"),
                             SUGERENCIA_GENERICA["APROBAR"])

    def test_no_altera_la_decision_ni_las_evidencias_registradas(self):
        registro = RegistroAuditoria()
        resultado = {
            "recomendacion": "RECHAZAR",
            "fundamentos": FUNDAMENTOS_TECNICOS,
            "evidencias": [{"observacion": "obs_3", "campo": "probabilidades.OFG", "valor": 0.91}],
            "evidencias_omitidas": 0,
            "limitaciones": ["La reevaluación usa el mismo clasificador."],
        }
        rec = registro.registrar_recomendacion(
            apelacion_id="ap-1", clave_analisis=("ap-1", 1, "t"), resultado=resultado,
            proveedor="simulado", modelo=None,
        )
        d = dto_recomendacion(rec)
        self.assertEqual(d["decision_sugerida"], "RECHAZAR")
        # Los datos técnicos siguen disponibles para el moderador como evidencias.
        self.assertEqual(d["evidencias"][0]["valor"], 0.91)
        self.assertEqual(d["limitaciones"], ["La reevaluación usa el mismo clasificador."])
        self.assertIsNone(TECNICO.search(d["justificacion_sugerida"]))
        self.assertEqual(d["naturaleza"]["justificacion_sugerida"], "Inferencia del modelo; no verificada.")
        self.assertTrue(d["requiere_decision_humana"])


class TestPrompt(unittest.TestCase):
    def test_el_prompt_pide_un_borrador_claro_sin_detalles_tecnicos(self):
        p = PROMPT_SISTEMA.casefold()
        for frase in (
            "borrador editable", "justificación que leerá el usuario", "1 a 3 frases breves",
            "lenguaje sencillo", "motivo concreto para aprobar o rechazar",
            "no incluyas probabilidades, porcentajes, márgenes, métricas",
            "número de infracciones anteriores", "detalles internos de la política de sanciones",
            "no inventes hechos", "inferencias como hechos comprobados",
            "solo recomiendas", "decisión final es siempre de un moderador",
            "no incluyas tu razonamiento interno",
        ):
            self.assertIn(frase.casefold(), p, frase)


class TestRuta(Base):
    def test_la_recomendacion_por_http_ofrece_un_borrador_sin_tecnicismos(self):
        a, res = self.crear()
        cat = res["categoria_predicha"]
        self.montar([turno_completo(), respuesta_final({
            "recomendacion": "RECHAZAR",
            "fundamentos": FUNDAMENTOS_TECNICOS,
            "evidencias": [ev("obs_2", "categoria", cat), ev("obs_3", "categoria_reevaluada", cat)],
            "limitaciones": [],
        })])
        r = self.recomendar(a.id)
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(d["justificacion_sugerida"],
                         "El comentario era una cita textual de una canción. "
                         "No iba dirigido a ninguna persona concreta.")
        self.assertIsNone(TECNICO.search(d["justificacion_sugerida"]))
        self.assertTrue(d["evidencias"])  # los datos técnicos siguen como evidencia
        # Solo recomienda: la apelación sigue pendiente.
        self.assertEqual(self.ap.obtener(a.id).estado, "PENDIENTE")


if __name__ == "__main__":
    unittest.main()
