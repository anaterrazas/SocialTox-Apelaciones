"""Pruebas de levantar_restriccion_si y ApelacionesStore.aprobar."""

import threading
import unittest
from datetime import datetime, timedelta, timezone

from api.apelaciones_store import (
    APROBADA,
    EXPIRADA,
    PENDIENTE,
    RECHAZADA,
    ApelacionExpiradaError,
    ApelacionNoEncontradaError,
    ApelacionYaResueltaError,
    DecisionInvalidaError,
    IdentificadorInvalidoError,
)
from api.apelaciones_store import ApelacionesStore
from api.incidentes_store import IncidentesStore
from api.moderation_store import ModerationStore
from tests.test_apelaciones_store import Base


class TestLevantarSi(unittest.TestCase):
    def setUp(self):
        self.ms = ModerationStore()

    def test_exito(self):
        fin = self.ms.aplicar_restriccion("s1", 5)
        self.assertTrue(self.ms.levantar_restriccion_si("s1", fin))
        self.assertIsNone(self.ms.obtener_restriccion("s1"))

    def test_inexistente_o_none(self):
        self.assertFalse(
            self.ms.levantar_restriccion_si("s1", datetime.now(timezone.utc))
        )
        self.ms.aplicar_restriccion("s1", 5)
        self.assertFalse(self.ms.levantar_restriccion_si("s1", None))
        self.assertIsNotNone(self.ms.obtener_restriccion("s1"))

    def test_reemplazada_no_se_borra(self):
        vieja = self.ms.aplicar_restriccion("s1", 5)
        nueva = self.ms.aplicar_restriccion("s1", 15)
        self.assertNotEqual(vieja, nueva)
        self.assertFalse(self.ms.levantar_restriccion_si("s1", vieja))
        self.assertEqual(self.ms.obtener_restriccion("s1"), nueva)

    def test_vencida(self):
        fin = self.ms.aplicar_restriccion("s1", -1)
        self.assertFalse(self.ms.levantar_restriccion_si("s1", fin))

    def test_otra_sesion_intacta_y_contadores(self):
        fin1 = self.ms.aplicar_restriccion("s1", 5)
        fin2 = self.ms.aplicar_restriccion("s2", 5)
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_advertencia_vulgaridad("s1")
        self.assertTrue(self.ms.levantar_restriccion_si("s1", fin1))
        self.assertEqual(self.ms.obtener_restriccion("s2"), fin2)
        self.assertEqual(self.ms.obtener_infracciones("s1"), 1)
        self.assertEqual(self.ms.obtener_advertencias_vulgaridad("s1"), 1)

    def test_levantar_restriccion_original_sin_cambios(self):
        self.ms.aplicar_restriccion("s1", 5)
        self.assertTrue(self.ms.levantar_restriccion("s1"))
        self.assertFalse(self.ms.levantar_restriccion("s1"))

    def test_concurrencia_solo_uno_gana(self):
        fin = self.ms.aplicar_restriccion("s1", 5)
        res = []
        hilos = [
            threading.Thread(
                target=lambda: res.append(
                    self.ms.levantar_restriccion_si("s1", fin)
                )
            )
            for _ in range(20)
        ]
        [h.start() for h in hilos]
        [h.join(timeout=30) for h in hilos]
        self.assertEqual(res.count(True), 1)


class TestAprobar(Base):
    def pendiente(self, sid="s1", n=2, minutos=5):
        return self.ap.crear(sid, self.restringir(sid, n=n, minutos=minutos), "m")

    def test_aprobar_levanta_solo_su_restriccion(self):
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_advertencia_vulgaridad("s1")
        a = self.pendiente("s1")
        self.pendiente("s2")
        r = self.ap.aprobar(a.id, "mod-1", "Justificación de prueba.")
        self.assertEqual(r.estado, APROBADA)
        self.assertEqual(r.moderador_id, "mod-1")
        self.assertIsNotNone(r.fecha_resolucion)
        self.assertIsNone(self.ms.obtener_restriccion("s1"))
        self.assertIsNotNone(self.ms.obtener_restriccion("s2"))
        self.assertEqual(self.ms.obtener_infracciones("s1"), 2)
        self.assertEqual(self.ms.obtener_advertencias_vulgaridad("s1"), 1)

    def test_aprobar_dos_veces(self):
        a = self.pendiente()
        self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
        with self.assertRaises(ApelacionYaResueltaError):
            self.ap.aprobar(a.id, "mod", "Justificación de prueba.")

    def test_aprobar_rechazada(self):
        a = self.pendiente()
        self.ap.resolver(a.id, RECHAZADA, "mod", "Justificación de prueba.")
        with self.assertRaises(ApelacionYaResueltaError):
            self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
        self.assertIsNotNone(self.ms.obtener_restriccion("s1"))

    def test_resolver_ya_no_admite_aprobada(self):
        a = self.pendiente()
        with self.assertRaises(DecisionInvalidaError):
            self.ap.resolver(a.id, APROBADA, "mod", "Justificación de prueba.")
        self.assertEqual(self.ap.obtener(a.id).estado, PENDIENTE)
        self.assertIsNotNone(self.ms.obtener_restriccion("s1"))

    def test_validaciones(self):
        a = self.pendiente()
        with self.assertRaises(ApelacionNoEncontradaError):
            self.ap.aprobar("no-existe", "mod", "Justificación de prueba.")
        for malo in ("", "  ", None, "x" * 129):
            with self.assertRaises(IdentificadorInvalidoError):
                self.ap.aprobar(malo, "mod", "Justificación de prueba.")
        for malo in ("", "  ", None, "m" * 101):
            with self.assertRaises(DecisionInvalidaError):
                self.ap.aprobar(a.id, malo, "Justificación de prueba.")
        self.assertEqual(self.ap.obtener(a.id).estado, PENDIENTE)

    def test_expirada_por_vencimiento(self):
        a = self.pendiente()
        self.ms.aplicar_restriccion("s1", -1)
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
        e = self.ap.obtener(a.id)
        self.assertEqual(e.estado, EXPIRADA)
        self.assertIsNone(e.moderador_id)

    def test_expirada_por_restriccion_levantada(self):
        a = self.pendiente()
        self.ms.levantar_restriccion("s1")
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
        self.assertEqual(self.ap.obtener(a.id).estado, EXPIRADA)

    def test_restriccion_reemplazada_sobrevive(self):
        a = self.pendiente(minutos=5)
        nueva = self.ms.aplicar_restriccion("s1", 15)  # sin incidente nuevo
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
        self.assertEqual(self.ms.obtener_restriccion("s1"), nueva)
        self.assertEqual(self.ap.obtener(a.id).estado, EXPIRADA)

    def test_restriccion_e_incidente_nuevos_sobreviven(self):
        a = self.pendiente(n=2, minutos=5)
        self.restringir("s1", n=3, minutos=15)
        nueva = self.ms.obtener_restriccion("s1")
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
        self.assertEqual(self.ms.obtener_restriccion("s1"), nueva)

    def test_incidente_sin_fecha_fin_no_levanta(self):
        # Incidente apelado que no coincide con el último restringido.
        a = self.pendiente(n=2, minutos=5)
        self.ms.aplicar_restriccion("s1", 15)
        self.restringir("s1", n=3, minutos=20)
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
        self.assertIsNotNone(self.ms.obtener_restriccion("s1"))

    def test_aprobaciones_concurrentes(self):
        a = self.pendiente()
        ok, fallos = [], []

        def aprobar(i):
            try:
                ok.append(self.ap.aprobar(a.id, f"mod{i}", "Justificación de prueba."))
            except ApelacionYaResueltaError:
                fallos.append(1)

        hilos = [threading.Thread(target=aprobar, args=(i,)) for i in range(20)]
        [h.start() for h in hilos]
        [h.join(timeout=30) for h in hilos]
        self.assertEqual(len(ok), 1)
        self.assertEqual(len(fallos), 19)
        self.assertIsNone(self.ms.obtener_restriccion("s1"))

    def test_humo_aprobar_concurrente_con_restriccion_nueva(self):
        """Prueba de HUMO con hilos reales (100 rondas).

        Complementa a la prueba determinista de TestVentanaCritica. No
        demuestra la ausencia de carreras: los hilos hacen muy poco trabajo
        y casi siempre se ejecutan en serie, por lo que no fuerza la ventana
        entre la validación y el levantamiento. Solo detecta fallos groseros.
        """
        for ronda in range(100):
            ms = ModerationStore()
            from api.apelaciones_store import ApelacionesStore
            from api.incidentes_store import IncidentesStore

            inc = IncidentesStore()
            ap = ApelacionesStore(ms, inc)
            self.ms, self.inc = ms, inc
            sid = f"s{ronda}"
            a = ap.crear(sid, self.restringir(sid, n=2, minutos=5), "m")
            nuevas = []

            def aprobar():
                try:
                    ap.aprobar(a.id, "mod", "Justificación de prueba.")
                except ApelacionExpiradaError:
                    pass

            def nueva_restriccion():
                self.restringir(sid, n=3, minutos=15)
                nuevas.append(ms.obtener_restriccion(sid))

            hilos = [
                threading.Thread(target=aprobar),
                threading.Thread(target=nueva_restriccion),
            ]
            [h.start() for h in hilos]
            [h.join(timeout=30) for h in hilos]
            # La restricción nueva (15 min) siempre sobrevive.
            vigente = ms.obtener_restriccion(sid)
            self.assertIsNotNone(vigente, f"ronda {ronda}")
            self.assertEqual(vigente, nuevas[0])
            self.assertIn(ap.obtener(a.id).estado, (APROBADA, EXPIRADA))


class ModeracionConInterferencia(ModerationStore):
    """ModerationStore que simula a OTRA petición: justo al ser invocado
    `levantar_restriccion_si` (es decir, DESPUÉS de que aprobar() validó la
    apelación y ANTES de comparar y borrar) aplica una restricción nueva y
    registra su incidente. Sin sleep ni hilos: la intercalación es exacta.

    Con defectuoso=True reemplaza el comparar y borrar por el error clásico:
    eliminar la restricción por session_id sin comparar fecha_fin.
    """

    def __init__(self, incidentes, bitacora, defectuoso=False):
        super().__init__()
        self.incidentes = incidentes
        self.bitacora = bitacora
        self.defectuoso = defectuoso
        self.nueva_fecha_fin = None

    def levantar_restriccion_si(self, session_id, fecha_fin_esperada):
        self.bitacora.append("interferencia: restricción nueva")
        self.nueva_fecha_fin = self.aplicar_restriccion(session_id, 15)
        self.incidentes.registrar(
            session_id,
            {
                "comentario": "otro comentario",
                "categoria_predicha": "OFG",
                "probabilidades": {"OFG": 0.9},
                "margen": 0.5,
            },
            {
                "infracciones": 3,
                "estado": "RESTRINGIDO",
                "duracion_minutos": 15,
                "fecha_fin": self.nueva_fecha_fin.isoformat(),
                "tipo_infraccion": "DIRECTA",
            },
        )
        self.bitacora.append("levantar_restriccion_si")
        if self.defectuoso:
            with self._lock:  # SIN comparar fecha_fin
                return self.restricciones.pop(session_id, None) is not None
        return super().levantar_restriccion_si(
            session_id, fecha_fin_esperada
        )


class IncidentesConBitacora(IncidentesStore):
    def __init__(self, bitacora):
        super().__init__()
        self.bitacora = bitacora

    def ultimo_restringido(self, session_id):
        self.bitacora.append("validación: ultimo_restringido")
        return super().ultimo_restringido(session_id)


class TestVentanaCritica(unittest.TestCase):
    """Fuerza de forma determinista la ventana entre la validación del
    incidente asociado y la llamada a levantar_restriccion_si()."""

    def escenario(self, defectuoso):
        bitacora = []
        inc = IncidentesConBitacora(bitacora)
        ms = ModeracionConInterferencia(inc, bitacora, defectuoso)
        ap = ApelacionesStore(ms, inc)

        ms.registrar_infraccion("s1")
        ms.registrar_infraccion("s1")
        ms.registrar_advertencia_vulgaridad("s1")
        fin_vieja = ms.aplicar_restriccion("s1", 5)
        incidente = inc.registrar(
            "s1",
            {
                "comentario": "c",
                "categoria_predicha": "OFG",
                "probabilidades": {"OFG": 0.9},
                "margen": 0.5,
            },
            {
                "infracciones": 2,
                "estado": "RESTRINGIDO",
                "duracion_minutos": 5,
                "fecha_fin": fin_vieja.isoformat(),
                "tipo_infraccion": "DIRECTA",
            },
        )
        apelacion = ap.crear("s1", incidente.id, "motivo")
        bitacora.clear()

        try:
            ap.aprobar(apelacion.id, "mod", "Justificación de prueba.")
            excepcion = None
        except ApelacionExpiradaError as error:
            excepcion = error

        return {
            "bitacora": bitacora,
            "excepcion": excepcion,
            "apelacion": ap.obtener(apelacion.id),
            "restriccion_actual": ms.obtener_restriccion("s1"),
            "fin_vieja": fin_vieja,
            "fin_nueva": ms.nueva_fecha_fin,
            "infracciones": ms.obtener_infracciones("s1"),
            "advertencias": ms.obtener_advertencias_vulgaridad("s1"),
        }

    @staticmethod
    def invariantes(r):
        """Lo que DEBE cumplirse; devuelve la lista de violaciones."""
        fallos = []
        if r["apelacion"].estado != EXPIRADA:
            fallos.append("la apelación no quedó EXPIRADA")
        if r["apelacion"].moderador_id is not None:
            fallos.append("una expiración no debe tener moderador")
        if r["restriccion_actual"] != r["fin_nueva"]:
            fallos.append("la restricción nueva no permanece activa")
        if (r["infracciones"], r["advertencias"]) != (2, 1):
            fallos.append("cambiaron los contadores")
        return fallos

    def test_implementacion_real_expira_y_conserva_la_restriccion_nueva(self):
        r = self.escenario(defectuoso=False)
        # La interferencia ocurrió después de validar y antes de levantar.
        b = r["bitacora"]
        self.assertIn("validación: ultimo_restringido", b)
        self.assertLess(
            max(i for i, e in enumerate(b) if e.startswith("validación")),
            b.index("interferencia: restricción nueva"),
        )
        self.assertLess(
            b.index("interferencia: restricción nueva"),
            b.index("levantar_restriccion_si"),
        )
        self.assertNotEqual(r["fin_vieja"], r["fin_nueva"])

        self.assertIsInstance(r["excepcion"], ApelacionExpiradaError)
        self.assertEqual(r["apelacion"].estado, EXPIRADA)
        self.assertIsNone(r["apelacion"].moderador_id)
        self.assertIsNotNone(r["apelacion"].fecha_resolucion)
        self.assertEqual(r["restriccion_actual"], r["fin_nueva"])
        self.assertEqual(r["infracciones"], 2)
        self.assertEqual(r["advertencias"], 1)
        self.assertEqual(self.invariantes(r), [])

    def test_la_prueba_detecta_la_implementacion_defectuosa(self):
        """Mismo escenario con borrado por session_id sin comparar fecha_fin:
        las invariantes deben fallar (no se modifica código productivo)."""
        r = self.escenario(defectuoso=True)
        self.assertIsNone(r["excepcion"])
        self.assertEqual(r["apelacion"].estado, APROBADA)
        self.assertIsNone(r["restriccion_actual"])  # borró la nueva
        fallos = self.invariantes(r)
        self.assertIn("la apelación no quedó EXPIRADA", fallos)
        self.assertIn("la restricción nueva no permanece activa", fallos)


if __name__ == "__main__":
    unittest.main()
