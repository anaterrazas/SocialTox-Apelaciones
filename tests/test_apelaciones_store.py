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
    JustificacionInvalidaError,
    MAX_LONGITUD_JUSTIFICACION,
    MAX_RESUELTAS_LISTADO,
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
        self.ap.resolver(a1.id, RECHAZADA, "mod", "Justificación de prueba.")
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
        r = self.ap.aprobar(a.id, "mod-1", "Justificación de prueba.")
        self.assertEqual(r.estado, APROBADA)
        self.assertEqual(r.moderador_id, "mod-1")
        self.assertIsNotNone(r.fecha_resolucion)
        self.assertEqual(self.ap.consultar("s1", a.id), r)

    def test_rechazar(self):
        a = self.nueva()
        r = self.ap.resolver(a.id, RECHAZADA, "mod-2", "Justificación de prueba.")
        self.assertEqual(r.estado, RECHAZADA)
        self.assertEqual(r.moderador_id, "mod-2")

    def test_no_resolver_dos_veces_ni_modificar(self):
        a = self.nueva()
        self.ap.resolver(a.id, RECHAZADA, "mod", "Justificación de prueba.")
        antes = self.ap.obtener(a.id)
        with self.assertRaises(ApelacionYaResueltaError):
            self.ap.resolver(a.id, RECHAZADA, "otro", "Justificación de prueba.")
        with self.assertRaises(ApelacionYaResueltaError):
            self.ap.aprobar(a.id, "otro", "Justificación de prueba.")
        self.assertEqual(self.ap.obtener(a.id), antes)

    def test_errores_de_resolucion(self):
        a = self.nueva()
        with self.assertRaises(ApelacionNoEncontradaError):
            self.ap.resolver("x", RECHAZADA, "mod", "Justificación de prueba.")
        with self.assertRaises(DecisionInvalidaError):
            self.ap.resolver(a.id, PENDIENTE, "mod", "Justificación de prueba.")
        with self.assertRaises(DecisionInvalidaError):
            self.ap.resolver(a.id, RECHAZADA, "  ", "Justificación de prueba.")
        with self.assertRaises(DecisionInvalidaError):
            self.ap.resolver(a.id, APROBADA, "mod", "Justificación de prueba.")  # solo vía aprobar()
        self.assertEqual(self.ap.obtener(a.id).estado, PENDIENTE)

    # ---- Justificación obligatoria (cierre de la Etapa 4F) ----------------
    INVALIDAS = (None, "", " ", "   \n\t  ", 123, ["texto"], "x" * (MAX_LONGITUD_JUSTIFICACION + 1))

    def test_justificacion_valida_se_guarda_normalizada(self):
        a = self.nueva()
        r = self.ap.aprobar(a.id, "mod", "  Revisado: era una cita.  \n")
        self.assertEqual(r.justificacion, "Revisado: era una cita.")
        self.assertEqual(self.ap.obtener(a.id).justificacion, "Revisado: era una cita.")
        b = self.ap.crear("s2", self.restringir("s2"), "m")
        r = self.ap.resolver(b.id, RECHAZADA, "mod", "\tOfensa directa.  ")
        self.assertEqual(r.justificacion, "Ofensa directa.")
        c = self.ap.crear("s3", self.restringir("s3"), "m")
        limite = "y" * MAX_LONGITUD_JUSTIFICACION
        self.assertEqual(self.ap.resolver(c.id, RECHAZADA, "mod", limite).justificacion, limite)

    def test_justificacion_es_obligatoria_en_la_firma(self):
        a = self.nueva()
        with self.assertRaises(TypeError):
            self.ap.aprobar(a.id, "mod")
        with self.assertRaises(TypeError):
            self.ap.resolver(a.id, RECHAZADA, "mod")
        self.assertEqual(self.ap.obtener(a.id).estado, PENDIENTE)

    def test_aprobar_rechaza_justificaciones_invalidas_sin_cambiar_nada(self):
        a = self.nueva()
        restriccion = self.ms.obtener_restriccion("s1")
        antes = self.ap.obtener(a.id)
        for just in self.INVALIDAS:
            with self.assertRaises(JustificacionInvalidaError, msg=repr(just)[:20]):
                self.ap.aprobar(a.id, "mod", just)
        self.assertEqual(self.ap.obtener(a.id), antes)
        self.assertEqual(self.ap.obtener(a.id).estado, PENDIENTE)
        self.assertIsNone(self.ap.obtener(a.id).justificacion)
        self.assertEqual(self.ms.obtener_restriccion("s1"), restriccion)  # no se levantó
        # Tras los intentos inválidos, una resolución válida sigue funcionando.
        self.assertEqual(self.ap.aprobar(a.id, "mod", "Válida.").estado, APROBADA)

    def test_resolver_rechaza_justificaciones_invalidas_sin_cambiar_nada(self):
        a = self.nueva()
        antes = self.ap.obtener(a.id)
        for just in self.INVALIDAS:
            with self.assertRaises(JustificacionInvalidaError, msg=repr(just)[:20]):
                self.ap.resolver(a.id, RECHAZADA, "mod", just)
        self.assertEqual(self.ap.obtener(a.id), antes)
        self.assertEqual(self.ap.listar_pendientes(), [antes])
        self.assertEqual(self.ap.resolver(a.id, RECHAZADA, "mod", "Válida.").estado, RECHAZADA)

    def test_justificacion_invalida_no_cuenta_como_resolucion(self):
        # Una resolución inválida no "consume" la apelación: no hay doble
        # resolución posible después de una válida.
        a = self.nueva()
        with self.assertRaises(JustificacionInvalidaError):
            self.ap.resolver(a.id, RECHAZADA, "mod", "   ")
        self.ap.aprobar(a.id, "mod", "Válida.")
        with self.assertRaises(ApelacionYaResueltaError):
            self.ap.resolver(a.id, RECHAZADA, "mod", "Otra válida.")
        self.assertEqual(self.ap.obtener(a.id).justificacion, "Válida.")

    def test_pendientes(self):
        a = self.nueva()
        self.assertEqual([x.id for x in self.ap.listar_pendientes()], [a.id])
        self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
        self.assertEqual(self.ap.listar_pendientes(), [])

    def test_aprobar_no_toca_moderacion(self):
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_advertencia_vulgaridad("s1")
        a = self.nueva()
        fin = self.ms.obtener_restriccion("s1")
        # Rechazar no toca la restricción ni los contadores.
        b = self.ap.crear("s2", self.restringir("s2"), "m")
        self.ap.resolver(b.id, RECHAZADA, "mod", "Justificación de prueba.")
        self.assertIsNotNone(self.ms.obtener_restriccion("s2"))
        # Aprobar levanta la restricción pero conserva los contadores.
        self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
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
                    ok.append(self.ap.aprobar(a.id, f"mod{i}", "Justificación de prueba."))
                else:
                    ok.append(self.ap.resolver(a.id, RECHAZADA, f"mod{i}", "Justificación de prueba."))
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
            self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.resolver(a.id, RECHAZADA, "mod", "Justificación de prueba.")
        e = self.ap.obtener(a.id)
        self.assertEqual(e.estado, EXPIRADA)
        self.assertIsNone(e.moderador_id)

    def test_resolver_detecta_vencimiento_sin_consultas_previas(self):
        a = self.pendiente()
        self.vencer()
        with self.assertRaises(ApelacionExpiradaError):
            self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
        self.assertEqual(self.ap.obtener(a.id).estado, EXPIRADA)

    def test_expirada_no_aparece_en_pendientes(self):
        a = self.pendiente("s1")
        b = self.pendiente("s2")
        self.vencer("s1")
        self.assertEqual([x.id for x in self.ap.listar_pendientes()], [b.id])
        self.assertNotIn(a.id, [x.id for x in self.ap.listar_pendientes()])

    def test_resueltas_no_expiran(self):
        a = self.pendiente()
        self.ap.aprobar(a.id, "mod", "Justificación de prueba.")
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
                    ok.append(self.ap.aprobar(a.id, f"mod{i}", "Justificación de prueba."))
                else:
                    ok.append(self.ap.resolver(a.id, RECHAZADA, f"mod{i}", "Justificación de prueba."))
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



class TestListarResueltas(Base):
    """Historial del moderador: APROBADAS y RECHAZADAS, recientes primero."""

    def resuelta(self, sid, decision, justificacion="Justificación de prueba."):
        self.restringir(sid)
        a = self.ap.crear(sid, self.inc.ultimo_restringido(sid).id, "motivo")
        if decision == APROBADA:
            return self.ap.aprobar(a.id, "mod-1", justificacion)
        return self.ap.resolver(a.id, RECHAZADA, "mod-1", justificacion)

    def fijar_resolucion(self, apelacion_id, minutos):
        from dataclasses import replace
        base = datetime(2026, 12, 1, tzinfo=timezone.utc)
        actual = self.ap._por_id[apelacion_id]
        self.ap._por_id[apelacion_id] = replace(
            actual, fecha_resolucion=base + timedelta(minutes=minutos)
        )

    def test_incluye_aprobadas_y_rechazadas_con_su_justificacion(self):
        ap = self.resuelta("s-ap", APROBADA, "  Era una cita textual.  ")
        re = self.resuelta("s-re", RECHAZADA, "Insulto directo.")
        resueltas = {a.id: a for a in self.ap.listar_resueltas()}
        self.assertEqual(set(resueltas), {ap.id, re.id})
        self.assertEqual(resueltas[ap.id].estado, APROBADA)
        self.assertEqual(resueltas[ap.id].justificacion, "Era una cita textual.")
        self.assertEqual(resueltas[re.id].estado, RECHAZADA)
        self.assertEqual(resueltas[re.id].justificacion, "Insulto directo.")

    def test_excluye_pendientes_y_expiradas(self):
        self.restringir("s-pend")
        pendiente = self.ap.crear("s-pend", self.inc.ultimo_restringido("s-pend").id, "m")
        self.restringir("s-exp")
        expirada = self.ap.crear("s-exp", self.inc.ultimo_restringido("s-exp").id, "m")
        self.ms.levantar_restriccion("s-exp")
        resuelta = self.resuelta("s-ok", RECHAZADA)
        self.assertEqual([a.id for a in self.ap.listar_resueltas()], [resuelta.id])
        self.assertEqual(self.ap.obtener(expirada.id).estado, EXPIRADA)  # _actualizar se aplicó
        self.assertIsNone(self.ap.obtener(expirada.id).justificacion)
        self.assertEqual([a.id for a in self.ap.listar_pendientes()], [pendiente.id])

    def test_orden_descendente_por_fecha_de_resolucion(self):
        ids = [self.resuelta(f"s-{i}", RECHAZADA).id for i in range(3)]
        for minutos, id_ in zip((20, 5, 40), ids):
            self.fijar_resolucion(id_, minutos)
        self.assertEqual([a.id for a in self.ap.listar_resueltas()], [ids[2], ids[0], ids[1]])

    def test_limite_de_100_las_mas_recientes(self):
        self.assertEqual(MAX_RESUELTAS_LISTADO, 100)
        ids = [self.resuelta(f"s-{i}", RECHAZADA if i % 2 else APROBADA).id for i in range(103)]
        for minutos, id_ in enumerate(ids):
            self.fijar_resolucion(id_, minutos)
        resueltas = self.ap.listar_resueltas()
        self.assertEqual(len(resueltas), 100)
        self.assertEqual([a.id for a in resueltas], list(reversed(ids))[:100])
        # Un límite mayor que el máximo no amplía la consulta.
        self.assertEqual(len(self.ap.listar_resueltas(limite=500)), 100)
        self.assertEqual(len(self.ap.listar_resueltas(limite=2)), 2)

    def test_lecturas_concurrentes_con_resoluciones(self):
        pendientes = []
        for i in range(30):
            self.restringir(f"c-{i}")
            pendientes.append(self.ap.crear(f"c-{i}", self.inc.ultimo_restringido(f"c-{i}").id, "m").id)
        errores = []

        def resolver_todas():
            for id_ in pendientes:
                self.ap.resolver(id_, RECHAZADA, "mod-1", "Justificación de prueba.")

        def leer():
            try:
                for _ in range(50):
                    for a in self.ap.listar_resueltas():
                        assert a.estado in (APROBADA, RECHAZADA)
                        assert a.justificacion
            except Exception as error:  # pragma: no cover - se informa abajo
                errores.append(error)

        hilos = [threading.Thread(target=resolver_todas)] + [threading.Thread(target=leer) for _ in range(3)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
        self.assertEqual(errores, [])
        self.assertEqual(len(self.ap.listar_resueltas()), 30)


if __name__ == "__main__":
    unittest.main()
