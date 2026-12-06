import threading
import unittest
from datetime import datetime, timedelta, timezone

from api.apelaciones_store import (
    APROBADA,
    PENDIENTE,
    RECHAZADA,
    Apelacion,
    ApelacionDuplicadaError,
    ApelacionesStore,
    ApelacionNoEncontradaError,
    ApelacionYaResueltaError,
    DecisionInvalidaError,
    EXPIRADA,
    ApelacionExpiradaError,
    IdentificadorInvalidoError,
    MotivoInvalidoError,
    RestriccionNoApelableError,
)
from api.incidentes_store import IncidentesStore
from api.moderation_store import ModerationStore


class Base(unittest.TestCase):
    def setUp(self):
        self.ms = ModerationStore()
        self.inc = IncidentesStore()
        self.ap = ApelacionesStore(self.ms, self.inc)

    def restringir(self, sid, n=2, minutos=5):
        """Simula una restricción real: store de moderación + incidente.

        Con `minutos` negativos la restricción nace ya vencida (se usa solo
        la API pública de ModerationStore).
        """
        fin = self.ms.aplicar_restriccion(sid, minutos)
        incidente = self.inc.registrar(
            sid,
            {
                "comentario": "c",
                "categoria_predicha": "OFG",
                "probabilidades": {"OFG": 0.9},
                "margen": 0.5,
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


class TestCreacionYConsulta(Base):
    def test_crear_y_consultar(self):
        iid = self.restringir("s1")
        a = self.ap.crear("s1", iid, "  fue un error  ")
        self.assertEqual(a.estado, PENDIENTE)
        self.assertEqual(a.session_id, "s1")
        self.assertEqual(a.incidente_id, iid)
        self.assertEqual(a.motivo, "fue un error")
        self.assertIsNone(a.fecha_resolucion)
        self.assertIsNone(a.moderador_id)
        self.assertEqual(a.fecha_creacion.tzinfo, timezone.utc)
        self.assertEqual(self.ap.consultar("s1", a.id), a)

    def test_historial_y_aislamiento(self):
        a1 = self.ap.crear("s1", self.restringir("s1"), "m1")
        a2 = self.ap.crear("s2", self.restringir("s2"), "m2")
        self.assertEqual([x.id for x in self.ap.historial("s1")], [a1.id])
        self.assertEqual([x.id for x in self.ap.historial("s2")], [a2.id])
        self.assertEqual(self.ap.historial("otra"), [])
        self.assertIsNone(self.ap.consultar("s2", a1.id))
        # No se puede apelar el incidente de otra sesión.
        with self.assertRaises(RestriccionNoApelableError):
            self.ap.crear("s2", self.restringir("s3"), "robo")

    def test_motivo_invalido(self):
        iid = self.restringir("s1")
        for motivo in ("", "   ", None, "x" * 1001):
            with self.assertRaises(MotivoInvalidoError):
                self.ap.crear("s1", iid, motivo)

    def test_segunda_apelacion_misma_restriccion(self):
        iid = self.restringir("s1")
        self.ap.crear("s1", iid, "m")
        with self.assertRaises(ApelacionDuplicadaError):
            self.ap.crear("s1", iid, "otra")

    def test_restriccion_inexistente(self):
        with self.assertRaises(RestriccionNoApelableError):
            self.ap.crear("s1", "no-existe", "m")
        # Incidente real pero sin restricción activa (levantada).
        iid = self.restringir("s1")
        self.ms.levantar_restriccion("s1")
        with self.assertRaises(RestriccionNoApelableError):
            self.ap.crear("s1", iid, "m")

    def test_restriccion_vencida(self):
        iid = self.restringir("s1", minutos=-1)
        with self.assertRaises(RestriccionNoApelableError):
            self.ap.crear("s1", iid, "m")

    def test_incidente_sin_restriccion_no_apelable(self):
        # Primera infracción: ADVERTENCIA, no hay restricción.
        i = self.inc.registrar(
            "s1",
            {"comentario": "c", "categoria_predicha": "OFG",
             "probabilidades": {"OFG": 0.9}, "margen": 0.5},
            {"infracciones": 1, "estado": "ADVERTENCIA",
             "tipo_infraccion": "DIRECTA"},
        )
        with self.assertRaises(RestriccionNoApelableError):
            self.ap.crear("s1", i.id, "m")

    def test_restriccion_posterior_permite_nueva_apelacion(self):
        i1 = self.restringir("s1", n=2)
        a1 = self.ap.crear("s1", i1, "m1")
        self.ap.resolver(a1.id, RECHAZADA, "mod")
        # La restricción vieja sigue sin poder reapelarse.
        with self.assertRaises(ApelacionDuplicadaError):
            self.ap.crear("s1", i1, "otra vez")
        # Restricción nueva -> nueva apelación posible.
        i2 = self.restringir("s1", n=3)
        a2 = self.ap.crear("s1", i2, "m2")
        self.assertNotEqual(a1.id, a2.id)
        self.assertEqual(len(self.ap.historial("s1")), 2)
        # La restricción anterior ya no es la vigente: no es apelable.
        with self.assertRaises(RestriccionNoApelableError):
            self.ap.crear("s1", i1, "m")


class TestResolucion(Base):
    def nueva(self):
        return self.ap.crear("s1", self.restringir("s1"), "m")

    def test_aprobar(self):
        a = self.nueva()
        r = self.ap.aprobar(a.id, "mod-1")
        self.assertEqual(r.estado, APROBADA)
        self.assertEqual(r.moderador_id, "mod-1")
        self.assertIsNotNone(r.fecha_resolucion)
        self.assertEqual(self.ap.consultar("s1", a.id), r)

    def test_rechazar(self):
        a = self.nueva()
        r = self.ap.resolver(a.id, RECHAZADA, "mod-2")
        self.assertEqual(r.estado, RECHAZADA)
        self.assertEqual(r.moderador_id, "mod-2")

    def test_no_resolver_dos_veces_ni_modificar(self):
        a = self.nueva()
        self.ap.resolver(a.id, RECHAZADA, "mod")
        antes = self.ap.obtener(a.id)
        with self.assertRaises(ApelacionYaResueltaError):
            self.ap.resolver(a.id, RECHAZADA, "otro")
        with self.assertRaises(ApelacionYaResueltaError):
            self.ap.aprobar(a.id, "otro")
        self.assertEqual(self.ap.obtener(a.id), antes)

    def test_errores_de_resolucion(self):
        a = self.nueva()
        with self.assertRaises(ApelacionNoEncontradaError):
            self.ap.resolver("x", RECHAZADA, "mod")
        with self.assertRaises(DecisionInvalidaError):
            self.ap.resolver(a.id, PENDIENTE, "mod")
        with self.assertRaises(DecisionInvalidaError):
            self.ap.resolver(a.id, RECHAZADA, "  ")
        with self.assertRaises(DecisionInvalidaError):
            self.ap.resolver(a.id, APROBADA, "mod")  # solo vía aprobar()
        self.assertEqual(self.ap.obtener(a.id).estado, PENDIENTE)

    def test_pendientes(self):
        a = self.nueva()
        self.assertEqual([x.id for x in self.ap.listar_pendientes()], [a.id])
        self.ap.aprobar(a.id, "mod")
        self.assertEqual(self.ap.listar_pendientes(), [])

    def test_aprobar_no_toca_moderacion(self):
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_advertencia_vulgaridad("s1")
        a = self.nueva()
        fin = self.ms.obtener_restriccion("s1")
        # Rechazar no toca la restricción ni los contadores.
        b = self.ap.crear("s2", self.restringir("s2"), "m")
        self.ap.resolver(b.id, RECHAZADA, "mod")
        self.assertIsNotNone(self.ms.obtener_restriccion("s2"))
        # Aprobar levanta la restricción pero conserva los contadores.
        self.ap.aprobar(a.id, "mod")
        self.assertEqual(self.ms.obtener_infracciones("s1"), 2)
        self.assertEqual(self.ms.obtener_advertencias_vulgaridad("s1"), 1)
        self.assertIsNotNone(fin)
        self.assertIsNone(self.ms.obtener_restriccion("s1"))


class TestCopiasYConcurrencia(Base):
    def test_copias_seguras(self):
        a = self.ap.crear("s1", self.restringir("s1"), "m")
        with self.assertRaises(Exception):
            a.estado = APROBADA  # inmutable
        h = self.ap.historial("s1")
        h.clear()
        self.assertEqual(len(self.ap.historial("s1")), 1)
        self.assertEqual(self.ap.consultar("s1", a.id).estado, PENDIENTE)
        self.assertIsInstance(self.ap.consultar("s1", a.id), Apelacion)

    def test_concurrencia_una_sola_apelacion(self):
        iid = self.restringir("s1")
        resultados, errores = [], []

        def intentar():
            try:
                resultados.append(self.ap.crear("s1", iid, "m"))
            except ApelacionDuplicadaError:
                errores.append(1)

        hilos = [threading.Thread(target=intentar) for _ in range(20)]
        [h.start() for h in hilos]
        [h.join(timeout=30) for h in hilos]
        self.assertFalse(any(h.is_alive() for h in hilos))
        self.assertEqual(len(resultados), 1)
        self.assertEqual(len(errores), 19)

    def test_concurrencia_una_sola_resolucion(self):
        a = self.ap.crear("s1", self.restringir("s1"), "m")
        ok, fallos = [], []

        def resolver(i):
            try:
                if i % 2:
                    ok.append(self.ap.aprobar(a.id, f"mod{i}"))
                else:
                    ok.append(self.ap.resolver(a.id, RECHAZADA, f"mod{i}"))
            except ApelacionYaResueltaError:
                fallos.append(1)

        hilos = [threading.Thread(target=resolver, args=(i,)) for i in range(20)]
        [h.start() for h in hilos]
        [h.join(timeout=30) for h in hilos]
        self.assertEqual(len(ok), 1)
        self.assertEqual(len(fallos), 19)
        self.assertEqual(self.ap.obtener(a.id), ok[0])


class TestExpiracion(Base):
    def vencer(self, sid="s1"):
        # Reemplaza la restricción por otra ya vencida (API pública).
        self.ms.aplicar_restriccion(sid, -1)

    def pendiente(self, sid="s1", n=2):
        return self.ap.crear(sid, self.restringir(sid, n=n), "m")

    def test_pendiente_pasa_a_expirada(self):
        a = self.pendiente()
        self.vencer()
        e = self.ap.obtener(a.id)
        self.assertEqual(e.estado, EXPIRADA)
        self.assertIsNotNone(e.fecha_resolucion)
        self.assertIsNone(e.moderador_id)
        self.assertEqual(self.ap.consultar("s1", a.id), e)

    def test_expira_si_se_levanta_la_restriccion(self):
        a = self.pendiente()
        self.ms.levantar_restriccion("s1")
        self.assertEqual(self.ap.obtener(a.id).estado, EXPIRADA)

    def test_no_aprobar_ni_rechazar_expirada(self):
        a = self.pendiente()
        self.vencer()
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.aprobar(a.id, "mod")
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.resolver(a.id, RECHAZADA, "mod")
        e = self.ap.obtener(a.id)
        self.assertEqual(e.estado, EXPIRADA)
        self.assertIsNone(e.moderador_id)

    def test_resolver_detecta_vencimiento_sin_consultas_previas(self):
        a = self.pendiente()
        self.vencer()
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.aprobar(a.id, "mod")
        self.assertEqual(self.ap.obtener(a.id).estado, EXPIRADA)

    def test_expirada_no_aparece_en_pendientes(self):
        a = self.pendiente("s1")
        b = self.pendiente("s2")
        self.vencer("s1")
        self.assertEqual([x.id for x in self.ap.listar_pendientes()], [b.id])
        self.assertNotIn(a.id, [x.id for x in self.ap.listar_pendientes()])

    def test_resueltas_no_expiran(self):
        a = self.pendiente()
        self.ap.aprobar(a.id, "mod")
        self.vencer()
        e = self.ap.obtener(a.id)
        self.assertEqual(e.estado, APROBADA)
        self.assertEqual(e.moderador_id, "mod")

    def test_expiracion_conserva_historial(self):
        a = self.pendiente()
        self.vencer()
        h = self.ap.historial("s1")
        self.assertEqual([x.id for x in h], [a.id])
        self.assertEqual(h[0].estado, EXPIRADA)
        self.assertEqual(h[0].motivo, "m")
        self.assertEqual(self.ap.consultar("s1", a.id).incidente_id, a.incidente_id)

    def test_expiracion_no_toca_contadores(self):
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_advertencia_vulgaridad("s1")
        a = self.pendiente()
        self.vencer()
        self.ap.obtener(a.id)
        self.assertEqual(self.ms.obtener_infracciones("s1"), 2)
        self.assertEqual(self.ms.obtener_advertencias_vulgaridad("s1"), 1)

    def test_restriccion_posterior_expira_la_anterior_y_permite_otra(self):
        a1 = self.pendiente(n=2)
        i2 = self.restringir("s1", n=3)  # nueva restricción
        self.assertEqual(self.ap.obtener(a1.id).estado, EXPIRADA)
        a2 = self.ap.crear("s1", i2, "m2")
        self.assertEqual(a2.estado, PENDIENTE)
        self.assertEqual(len(self.ap.historial("s1")), 2)

    def test_concurrencia_resolucion_opuesta(self):
        a = self.pendiente()
        ok, otros = [], []

        def resolver(i):
            try:
                if i % 2:
                    ok.append(self.ap.aprobar(a.id, f"mod{i}"))
                else:
                    ok.append(self.ap.resolver(a.id, RECHAZADA, f"mod{i}"))
            except (ApelacionYaResueltaError, ApelacionExpiradaError) as e:
                otros.append(e)

        hilos = [threading.Thread(target=resolver, args=(i,)) for i in range(20)]
        [h.start() for h in hilos]
        [h.join(timeout=30) for h in hilos]
        self.assertFalse(any(h.is_alive() for h in hilos))
        self.assertEqual(len(ok), 1)
        self.assertEqual(len(otros), 19)
        self.assertEqual(self.ap.obtener(a.id), ok[0])

    def test_concurrencia_expiracion_y_consultas(self):
        a = self.pendiente()
        self.vencer()
        resultados = []

        def leer():
            resultados.append(self.ap.obtener(a.id))
            self.ap.listar_pendientes()

        hilos = [threading.Thread(target=leer) for _ in range(20)]
        [h.start() for h in hilos]
        [h.join(timeout=30) for h in hilos]
        self.assertFalse(any(h.is_alive() for h in hilos))
        self.assertEqual({x.fecha_resolucion for x in resultados}.__len__(), 1)
        self.assertTrue(all(x.estado == EXPIRADA for x in resultados))


class TestIdentificadores(Base):
    def test_ids_invalidos(self):
        iid = self.restringir("s1")
        for sid, inc in (("", iid), ("  ", iid), (None, iid), (5, iid),
                         ("s1", ""), ("s1", "  "), ("s1", None),
                         ("s" * 129, iid), ("s1", "i" * 129)):
            with self.assertRaises(IdentificadorInvalidoError):
                self.ap.crear(sid, inc, "m")

    def test_limite_50_por_sesion(self):
        from api.apelaciones_store import LimiteApelacionesError

        for n in range(50):
            self.ap.crear("s1", self.restringir("s1", n=n + 2), "m")
        with self.assertRaises(LimiteApelacionesError):
            self.ap.crear("s1", self.restringir("s1", n=60), "m")


if __name__ == "__main__":
    unittest.main()
