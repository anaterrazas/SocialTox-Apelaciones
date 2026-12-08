"""Pruebas de la Etapa 2B: almacén de análisis (api/analisis_store.py).

Reloj inyectable: ninguna prueba usa sleep() ni esperas reales.
"""

import ast
import copy
import dataclasses
import json
import socket
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from api.analisis_store import (
    CODIGO_EXPIRADO,
    COMPLETADO,
    EN_CURSO,
    ESTADOS,
    FALLIDO,
    LIMITE_POR_APELACION,
    LIMITE_POR_DIA,
    LIMITE_POR_HORA,
    AnalisisEnCursoError,
    AnalisisNoEncontradoError,
    AnalisisNoEnCursoError,
    AnalisisStore,
    CodigoErrorInvalidoError,
    IdentificadorInvalidoError,
    LimiteAnalisisError,
    ResultadoInvalidoError,
    descongelar,
)
from api.apelaciones_store import ApelacionesStore
from api.incidentes_store import IncidentesStore
from api.moderation_store import ModerationStore

RAIZ = Path(__file__).resolve().parent.parent
T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
RESULTADO = {
    "recomendacion": "APROBAR",
    "confianza": 0.8,
    "factores": ["coherente con la política", "sin reincidencia"],
    "detalle": {"nivel": 2, "revisar": False},
}


class Reloj:
    def __init__(self, inicio=T0):
        self.ahora = inicio

    def __call__(self):
        return self.ahora

    def avanzar(self, **kw):
        self.ahora += timedelta(**kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.reloj = Reloj()
        self.s = self.crear()

    def crear(self, **kw):
        kw.setdefault("reloj", self.reloj)
        return AnalisisStore(**kw)

    def iniciar(self, apelacion="ap-1", store=None, **kw):
        return (store or self.s).reclamar(apelacion, **kw).analisis

    def completada(self, apelacion="ap-1", store=None):
        store = store or self.s
        a = store.reclamar(apelacion).analisis
        return store.completar(a.id, RESULTADO)


class TestCicloDeVida(Base):
    def test_01_inicio_correcto(self):
        r = self.s.reclamar("ap-1")
        self.assertTrue(r.iniciado)
        self.assertFalse(r.desde_cache)
        a = r.analisis
        self.assertEqual(a.estado, EN_CURSO)
        self.assertEqual(a.apelacion_id, "ap-1")
        self.assertEqual(a.intento, 1)
        self.assertFalse(a.es_reanalisis)
        self.assertEqual(a.fecha_inicio, T0)
        self.assertIsNone(a.fecha_fin)
        self.assertIsNone(a.duracion_segundos)
        self.assertIsNone(a.codigo_error)
        self.assertIsNone(a.resultado)
        self.assertEqual(len(a.id), 32)
        self.assertEqual(self.s.consultar_estado("ap-1"), EN_CURSO)
        self.assertEqual(self.s.obtener("ap-1"), a)

    def test_estados_definidos_sin_insuficiente(self):
        self.assertEqual(set(ESTADOS), {"EN_CURSO", "COMPLETADO", "FALLIDO"})
        self.assertNotIn("INSUFICIENTE", ESTADOS)

    def test_recomendacion_insuficiente_deja_el_analisis_completado(self):
        a = self.iniciar()
        r = self.s.completar(a.id, {"recomendacion": "INSUFICIENTE"})
        self.assertEqual(r.estado, COMPLETADO)
        self.assertEqual(self.s.obtener_resultado("ap-1")["recomendacion"], "INSUFICIENTE")

    def test_02_segundo_analisis_simultaneo_rechazado(self):
        self.iniciar()
        with self.assertRaises(AnalisisEnCursoError):
            self.s.reclamar("ap-1")
        with self.assertRaises(AnalisisEnCursoError):
            self.s.reclamar("ap-1", reanalizar=True)
        self.assertEqual(len(self.s.historial("ap-1")), 1)
        self.assertEqual(self.s.uso_actual()["ultima_hora"], 1)  # no consumió cupo

    def test_04_completar(self):
        a = self.iniciar()
        self.reloj.avanzar(seconds=12.5)
        c = self.s.completar(a.id, RESULTADO)
        self.assertEqual(c.estado, COMPLETADO)
        self.assertEqual(c.id, a.id)
        self.assertEqual(c.fecha_fin, T0 + timedelta(seconds=12.5))
        self.assertEqual(c.duracion_segundos, 12.5)
        self.assertIsNone(c.codigo_error)
        self.assertEqual(descongelar(c.resultado), RESULTADO)
        self.assertEqual(descongelar(self.s.obtener_resultado("ap-1")), RESULTADO)
        self.assertEqual(self.s.consultar_estado("ap-1"), COMPLETADO)

    def test_05_completar_inexistente(self):
        for malo in ("no-existe", "", None, 5, ["x"]):
            with self.assertRaises(AnalisisNoEncontradoError):
                self.s.completar(malo, RESULTADO)
            with self.assertRaises(AnalisisNoEncontradoError):
                self.s.fallar(malo)

    def test_06_completar_dos_veces_no_sobrescribe(self):
        a = self.iniciar()
        self.s.completar(a.id, RESULTADO)
        with self.assertRaises(AnalisisNoEnCursoError):
            self.s.completar(a.id, {"recomendacion": "RECHAZAR"})
        with self.assertRaises(AnalisisNoEnCursoError):
            self.s.fallar(a.id)
        self.assertEqual(descongelar(self.s.obtener_resultado("ap-1")), RESULTADO)
        self.assertEqual(self.s.consultar_estado("ap-1"), COMPLETADO)

    def test_07_marcar_fallido(self):
        a = self.iniciar()
        self.reloj.avanzar(seconds=3)
        f = self.s.fallar(a.id, "ERROR_PROVEEDOR")
        self.assertEqual(f.estado, FALLIDO)
        self.assertEqual(f.codigo_error, "ERROR_PROVEEDOR")
        self.assertEqual(f.fecha_fin, T0 + timedelta(seconds=3))
        self.assertEqual(f.duracion_segundos, 3.0)
        self.assertIsNone(f.resultado)
        self.assertIsNone(self.s.obtener_resultado("ap-1"))
        self.assertEqual(self.s.fallar.__defaults__, ("ERROR_INTERNO",))
        with self.assertRaises(AnalisisNoEnCursoError):
            self.s.completar(a.id, RESULTADO)  # un fallido no se completa

    def test_codigo_de_error_debe_ser_generico(self):
        a = self.iniciar()
        for malo in (
            "Connection refused: sk-ant-xyz",
            "error en minusculas",
            "ab",
            "X" * 41,
            "",
            None,
            500,
            "ERROR\nINTERNO",
            "ERROR-INTERNO",
        ):
            with self.assertRaises(CodigoErrorInvalidoError, msg=repr(malo)):
                self.s.fallar(a.id, malo)
        self.assertEqual(self.s.consultar_estado("ap-1"), EN_CURSO)

    def test_08_reintento_de_fallido(self):
        a = self.iniciar()
        self.s.fallar(a.id, "ERROR_PROVEEDOR")
        r = self.s.reclamar("ap-1")
        self.assertTrue(r.iniciado)
        self.assertEqual(r.analisis.intento, 2)
        self.assertFalse(r.analisis.es_reanalisis)  # nunca hubo resultado
        self.assertNotEqual(r.analisis.id, a.id)
        self.assertEqual(
            [x.estado for x in self.s.historial("ap-1")], [FALLIDO, EN_CURSO]
        )
        self.s.completar(r.analisis.id, RESULTADO)
        self.assertEqual(self.s.consultar_estado("ap-1"), COMPLETADO)

    def test_09_resultado_completado_como_cache(self):
        c = self.completada()
        usos = dict(self.s.uso_actual())
        for _ in range(3):
            r = self.s.reclamar("ap-1")
            self.assertFalse(r.iniciado)
            self.assertTrue(r.desde_cache)
            self.assertEqual(r.analisis.id, c.id)
            self.assertEqual(descongelar(r.analisis.resultado), RESULTADO)
        self.assertEqual(dict(self.s.uso_actual()), usos)  # el caché no consume cupo
        self.assertEqual(len(self.s.historial("ap-1")), 1)

    def test_10_reanalisis_explicito(self):
        c1 = self.completada()
        r = self.s.reclamar("ap-1", reanalizar=True)
        self.assertTrue(r.iniciado)
        self.assertTrue(r.analisis.es_reanalisis)
        self.assertEqual(r.analisis.intento, 2)
        # Mientras corre, el resultado previo sigue consultable.
        self.assertEqual(self.s.consultar_estado("ap-1"), EN_CURSO)
        self.assertEqual(descongelar(self.s.obtener_resultado("ap-1")), RESULTADO)
        nuevo = {"recomendacion": "RECHAZAR"}
        c2 = self.s.completar(r.analisis.id, nuevo)
        self.assertEqual(descongelar(self.s.obtener_resultado("ap-1")), nuevo)
        self.assertEqual(self.s.reclamar("ap-1").analisis.id, c2.id)
        self.assertEqual([a.id for a in self.s.historial("ap-1")], [c1.id, c2.id])

    def test_reanalisis_fallido_conserva_el_resultado_previo_como_cache(self):
        c1 = self.completada()
        r = self.s.reclamar("ap-1", reanalizar=True)
        self.s.fallar(r.analisis.id, "ERROR_PROVEEDOR")
        self.assertEqual(self.s.consultar_estado("ap-1"), FALLIDO)
        self.assertEqual(descongelar(self.s.obtener_resultado("ap-1")), RESULTADO)
        cache = self.s.reclamar("ap-1")
        self.assertTrue(cache.desde_cache)
        self.assertEqual(cache.analisis.id, c1.id)

    def test_reanalizar_sin_resultado_previo_es_un_inicio_normal(self):
        r = self.s.reclamar("ap-1", reanalizar=True)
        self.assertTrue(r.iniciado)
        self.assertFalse(r.analisis.es_reanalisis)

    def test_consultas_sin_datos(self):
        self.assertIsNone(self.s.obtener("ap-x"))
        self.assertIsNone(self.s.consultar_estado("ap-x"))
        self.assertIsNone(self.s.obtener_resultado("ap-x"))
        self.assertEqual(self.s.historial("ap-x"), ())

    def test_validacion_de_identificadores_y_configuracion(self):
        for malo in ("", "   ", None, 5, "x" * 101, "a\x00b", "a​b"):
            with self.assertRaises(IdentificadorInvalidoError, msg=repr(malo)):
                self.s.reclamar(malo)
            with self.assertRaises(IdentificadorInvalidoError):
                self.s.obtener(malo)
        with self.assertRaises(ValueError):
            self.s.reclamar("ap-1", reanalizar="si")
        for kw in (
            {"max_por_hora": 0}, {"max_por_dia": -1}, {"max_por_apelacion": True},
            {"max_por_hora": 1.5}, {"max_por_dia": 10**6},
            {"timeout_en_curso_segundos": 0}, {"timeout_en_curso_segundos": float("nan")},
            {"timeout_en_curso_segundos": "5"}, {"reloj": "no-callable"},
        ):
            with self.assertRaises(ValueError, msg=str(kw)):
                AnalisisStore(**kw)
        naive = AnalisisStore(reloj=lambda: datetime(2026, 1, 1))
        with self.assertRaises(ValueError):
            naive.reclamar("ap-1")

    def test_valores_por_defecto(self):
        s = AnalisisStore()
        self.assertEqual(
            (s._max_por_hora, s._max_por_dia, s._max_por_apelacion), (3, 10, 2)
        )
        self.assertEqual(s._timeout, timedelta(seconds=180))
        self.assertTrue(s.reclamar("ap-1").iniciado)  # reloj real utilizable


class TestVencimiento(Base):
    def test_03_recuperacion_de_en_curso_vencido(self):
        viejo = self.iniciar()
        self.reloj.avanzar(seconds=179)
        with self.assertRaises(AnalisisEnCursoError):
            self.s.reclamar("ap-1")  # aún no vence
        self.reloj.avanzar(seconds=1)  # 180 s exactos
        r = self.s.reclamar("ap-1")
        self.assertTrue(r.iniciado)
        self.assertEqual(r.analisis.intento, 2)
        self.assertNotEqual(r.analisis.id, viejo.id)
        traza = self.s.historial("ap-1")[0]
        self.assertEqual(traza.id, viejo.id)
        self.assertEqual(traza.estado, FALLIDO)
        self.assertEqual(traza.codigo_error, CODIGO_EXPIRADO)
        self.assertEqual(traza.fecha_fin, T0 + timedelta(seconds=180))
        self.assertEqual(traza.duracion_segundos, 180.0)

    def test_el_vencimiento_es_perezoso_al_consultar(self):
        self.iniciar()
        self.reloj.avanzar(seconds=500)
        a = self.s.obtener("ap-1")
        self.assertEqual(a.estado, FALLIDO)
        self.assertEqual(a.codigo_error, CODIGO_EXPIRADO)
        self.assertEqual(self.s.consultar_estado("ap-1"), FALLIDO)

    def test_completar_tardio_del_intento_vencido_se_rechaza(self):
        viejo = self.iniciar()
        self.reloj.avanzar(seconds=181)
        with self.assertRaises(AnalisisNoEnCursoError):
            self.s.completar(viejo.id, RESULTADO)
        with self.assertRaises(AnalisisNoEnCursoError):
            self.s.fallar(viejo.id)
        self.assertIsNone(self.s.obtener_resultado("ap-1"))

    def test_el_intento_vencido_no_estorba_al_nuevo(self):
        viejo = self.iniciar()
        self.reloj.avanzar(seconds=200)
        nuevo = self.s.reclamar("ap-1").analisis
        with self.assertRaises(AnalisisNoEnCursoError):
            self.s.completar(viejo.id, {"recomendacion": "VIEJO"})
        self.s.completar(nuevo.id, {"recomendacion": "NUEVO"})
        self.assertEqual(self.s.obtener_resultado("ap-1")["recomendacion"], "NUEVO")

    def test_la_recuperacion_respeta_los_limites(self):
        s = self.crear(max_por_hora=1)
        self.iniciar(store=s)
        self.reloj.avanzar(seconds=181)
        with self.assertRaises(LimiteAnalisisError) as c:
            s.reclamar("ap-1")
        self.assertEqual(c.exception.limite, LIMITE_POR_HORA)
        # La traza del vencimiento se conserva aunque no se pudiera reintentar.
        self.assertEqual(s.obtener("ap-1").codigo_error, CODIGO_EXPIRADO)
        s2 = self.crear(max_por_apelacion=1)
        self.iniciar(store=s2)
        self.reloj.avanzar(seconds=181)
        with self.assertRaises(LimiteAnalisisError) as c:
            s2.reclamar("ap-1")
        self.assertEqual(c.exception.limite, LIMITE_POR_APELACION)

    def test_timeout_configurable(self):
        s = self.crear(timeout_en_curso_segundos=10)
        s.reclamar("ap-1")
        self.reloj.avanzar(seconds=9)
        self.assertEqual(s.consultar_estado("ap-1"), EN_CURSO)
        self.reloj.avanzar(seconds=1)
        self.assertEqual(s.consultar_estado("ap-1"), FALLIDO)

    def test_no_se_crean_hilos_ni_temporizadores(self):
        antes = threading.active_count()
        self.iniciar()
        self.reloj.avanzar(seconds=1000)
        self.s.obtener("ap-1")
        self.assertEqual(threading.active_count(), antes)


class TestLimites(Base):
    def test_11_limite_de_ejecuciones_por_apelacion(self):
        s = self.crear(max_por_hora=100, max_por_dia=100)
        a = self.iniciar(store=s)
        s.fallar(a.id)
        b = s.reclamar("ap-1").analisis  # 2.ª ejecución
        s.fallar(b.id)
        with self.assertRaises(LimiteAnalisisError) as c:
            s.reclamar("ap-1")
        self.assertEqual(c.exception.limite, LIMITE_POR_APELACION)
        self.assertEqual(len(s.historial("ap-1")), 2)
        # Otra apelación no se ve afectada.
        self.assertTrue(s.reclamar("ap-2").iniciado)

    def test_el_reanalisis_cuenta_para_el_limite_por_apelacion(self):
        self.completada()  # 1.ª
        r = self.s.reclamar("ap-1", reanalizar=True)  # 2.ª
        self.s.completar(r.analisis.id, RESULTADO)
        with self.assertRaises(LimiteAnalisisError) as c:
            self.s.reclamar("ap-1", reanalizar=True)
        self.assertEqual(c.exception.limite, LIMITE_POR_APELACION)
        self.assertTrue(self.s.reclamar("ap-1").desde_cache)  # el caché sigue disponible

    def test_limite_por_apelacion_configurable(self):
        s = self.crear(max_por_apelacion=1)
        self.completada(store=s)
        with self.assertRaises(LimiteAnalisisError):
            s.reclamar("ap-1", reanalizar=True)
        s3 = self.crear(max_por_apelacion=3, max_por_hora=50, max_por_dia=50)
        for _ in range(3):
            a = s3.reclamar("ap-1", reanalizar=True).analisis
            s3.completar(a.id, RESULTADO)
        with self.assertRaises(LimiteAnalisisError):
            s3.reclamar("ap-1", reanalizar=True)

    def test_12_limite_por_hora(self):
        for n in range(3):
            self.iniciar(f"ap-{n}")
            self.reloj.avanzar(minutes=1)
        with self.assertRaises(LimiteAnalisisError) as c:
            self.s.reclamar("ap-9")
        self.assertEqual(c.exception.limite, LIMITE_POR_HORA)
        # El primer inicio fue a T0; libera cupo a T0+1h (ahora = T0+3min).
        self.assertEqual(c.exception.reintentar_despues_segundos, 57 * 60)
        self.assertIsNone(self.s.obtener("ap-9"))  # el rechazo no deja rastro
        self.assertEqual(self.s.uso_actual()["ultima_hora"], 3)

    def test_la_cache_y_los_rechazos_no_consumen_limite_horario(self):
        self.completada("ap-0")
        for _ in range(10):
            self.s.reclamar("ap-0")  # caché
        self.iniciar("ap-1")
        self.iniciar("ap-2")
        self.assertEqual(self.s.uso_actual()["ultima_hora"], 3)

    def test_13_limite_por_dia(self):
        s = self.crear(max_por_hora=100, max_por_dia=10)
        for n in range(10):
            s.reclamar(f"ap-{n}")
            self.reloj.avanzar(minutes=30)  # 10 inicios en 4 h 30 min
        with self.assertRaises(LimiteAnalisisError) as c:
            s.reclamar("ap-x")
        self.assertEqual(c.exception.limite, LIMITE_POR_DIA)
        # El primero (T0) sale de la ventana en T0+24h; ahora = T0+5h.
        self.assertEqual(c.exception.reintentar_despues_segundos, 19 * 3600)

    def test_el_limite_diario_tambien_se_alcanza_respetando_el_horario(self):
        # 3 por hora durante 4 horas = 12 > 10: el 11.º cae por el límite diario.
        usados = 0
        error = None
        for hora in range(4):
            for n in range(3):
                try:
                    self.s.reclamar(f"ap-{hora}-{n}")
                    usados += 1
                except LimiteAnalisisError as e:
                    error = e
            self.reloj.avanzar(hours=1)
        self.assertEqual(usados, 10)
        self.assertEqual(error.limite, LIMITE_POR_DIA)

    def test_14_ventana_por_hora_se_libera_exactamente_al_cumplirse(self):
        for n in range(3):
            self.iniciar(f"ap-{n}")
        self.reloj.avanzar(minutes=59, seconds=59)
        with self.assertRaises(LimiteAnalisisError):
            self.s.reclamar("ap-9")
        self.reloj.avanzar(seconds=1)  # exactamente 1 h después de los inicios
        self.assertTrue(self.s.reclamar("ap-9").iniciado)
        # Ahora hay 1 inicio en la hora; caben 2 más, no 3.
        self.assertTrue(self.s.reclamar("ap-10").iniciado)
        self.assertTrue(self.s.reclamar("ap-11").iniciado)
        with self.assertRaises(LimiteAnalisisError):
            self.s.reclamar("ap-12")

    def test_14_ventana_deslizante_libera_de_uno_en_uno(self):
        self.iniciar("ap-0")
        self.reloj.avanzar(minutes=20)
        self.iniciar("ap-1")
        self.reloj.avanzar(minutes=20)
        self.iniciar("ap-2")
        self.reloj.avanzar(minutes=20)  # T0+60: ap-0 sale; ap-1 y ap-2 siguen
        self.assertEqual(self.s.uso_actual()["ultima_hora"], 2)
        self.assertTrue(self.s.reclamar("ap-3").iniciado)
        with self.assertRaises(LimiteAnalisisError):
            self.s.reclamar("ap-4")
        self.reloj.avanzar(minutes=20)  # sale ap-1
        self.assertTrue(self.s.reclamar("ap-4").iniciado)

    def test_14_ventana_diaria_se_libera_a_las_24_horas(self):
        s = self.crear(max_por_hora=100, max_por_dia=2)
        s.reclamar("ap-0")
        self.reloj.avanzar(hours=10)
        s.reclamar("ap-1")
        self.reloj.avanzar(hours=13, minutes=59, seconds=59)  # T0 + 23:59:59
        with self.assertRaises(LimiteAnalisisError) as c:
            s.reclamar("ap-2")
        self.assertEqual(c.exception.limite, LIMITE_POR_DIA)
        self.assertEqual(c.exception.reintentar_despues_segundos, 1)
        self.reloj.avanzar(seconds=1)  # T0 + 24:00:00
        self.assertTrue(s.reclamar("ap-2").iniciado)
        self.assertEqual(s.uso_actual()["ultimo_dia"], 2)

    def test_los_inicios_viejos_se_purgan(self):
        for n in range(3):
            self.iniciar(f"ap-{n}")
        self.reloj.avanzar(hours=25)
        self.iniciar("ap-nuevo")
        self.assertEqual(len(self.s._inicios), 1)

    def test_limites_configurables(self):
        s = self.crear(max_por_hora=1, max_por_dia=1)
        s.reclamar("ap-0")
        with self.assertRaises(LimiteAnalisisError):
            s.reclamar("ap-1")

    def test_un_fallo_tambien_consume_cupo(self):
        for n in range(3):
            self.s.fallar(self.iniciar(f"ap-{n}").id)
        with self.assertRaises(LimiteAnalisisError) as c:
            self.s.reclamar("ap-9")
        self.assertEqual(c.exception.limite, LIMITE_POR_HORA)

    def test_orden_de_comprobacion_apelacion_primero(self):
        s = self.crear(max_por_hora=1, max_por_apelacion=1)
        a = s.reclamar("ap-1").analisis
        s.fallar(a.id)
        with self.assertRaises(LimiteAnalisisError) as c:
            s.reclamar("ap-1")
        self.assertEqual(c.exception.limite, LIMITE_POR_APELACION)


class TestConcurrencia(Base):
    def correr(self, n, objetivo):
        barrera = threading.Barrier(n)
        resultados = [None] * n

        def trabajo(i):
            barrera.wait(timeout=10)
            try:
                resultados[i] = ("ok", objetivo(i))
            except Exception as e:  # noqa: BLE001 - se clasifica en la prueba
                resultados[i] = ("err", e)

        hilos = [threading.Thread(target=trabajo, args=(i,)) for i in range(n)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(timeout=20)
        self.assertFalse(any(h.is_alive() for h in hilos))
        return resultados

    def test_15_un_solo_ganador_por_apelacion(self):
        s = self.crear(max_por_hora=1000, max_por_dia=1000)
        res = self.correr(40, lambda i: s.reclamar("ap-1"))
        ok = [r for t, r in res if t == "ok"]
        err = [r for t, r in res if t == "err"]
        self.assertEqual(len(ok), 1)
        self.assertTrue(ok[0].iniciado)
        self.assertEqual(len(err), 39)
        self.assertTrue(all(isinstance(e, AnalisisEnCursoError) for e in err))
        self.assertEqual(len(s.historial("ap-1")), 1)

    def test_15_reanalisis_concurrentes_no_se_solapan(self):
        s = self.crear(max_por_hora=1000, max_por_dia=1000, max_por_apelacion=5)
        self.completada(store=s)
        res = self.correr(30, lambda i: s.reclamar("ap-1", reanalizar=True))
        self.assertEqual(sum(1 for t, _ in res if t == "ok"), 1)
        self.assertEqual(
            [x.estado for x in s.historial("ap-1")].count(EN_CURSO), 1
        )

    def test_15_limite_horario_global_bajo_concurrencia(self):
        s = self.crear(max_por_hora=3, max_por_dia=10)
        res = self.correr(30, lambda i: s.reclamar(f"ap-{i}"))
        ok = [r for t, r in res if t == "ok"]
        err = [r for t, r in res if t == "err"]
        self.assertEqual(len(ok), 3)
        self.assertTrue(all(isinstance(e, LimiteAnalisisError) for e in err))
        self.assertEqual(s.uso_actual()["ultima_hora"], 3)

    def test_15_limite_por_apelacion_bajo_concurrencia(self):
        s = self.crear(max_por_hora=1000, max_por_dia=1000, max_por_apelacion=2)

        def ciclo(i):
            r = s.reclamar("ap-1")
            if r.iniciado:
                s.fallar(r.analisis.id)
            return r

        res = self.correr(40, ciclo)
        iniciados = sum(1 for t, r in res if t == "ok" and r.iniciado)
        self.assertLessEqual(iniciados, 2)
        self.assertLessEqual(len(s.historial("ap-1")), 2)

    def test_15_completar_concurrente_solo_una_vez(self):
        a = self.iniciar()
        res = self.correr(20, lambda i: self.s.completar(a.id, {"recomendacion": f"R{i}"}))
        self.assertEqual(sum(1 for t, _ in res if t == "ok"), 1)
        self.assertTrue(
            all(isinstance(r, AnalisisNoEnCursoError) for t, r in res if t == "err")
        )
        ganador = next(r for t, r in res if t == "ok")
        self.assertEqual(self.s.obtener_resultado("ap-1")["recomendacion"],
                         ganador.resultado["recomendacion"])

    def test_15_completar_y_fallar_compiten_sin_doble_estado(self):
        a = self.iniciar()

        def objetivo(i):
            if i % 2:
                return self.s.completar(a.id, RESULTADO)
            return self.s.fallar(a.id)

        res = self.correr(20, objetivo)
        self.assertEqual(sum(1 for t, _ in res if t == "ok"), 1)
        final = self.s.obtener("ap-1")
        self.assertIn(final.estado, (COMPLETADO, FALLIDO))
        self.assertEqual(final.resultado is not None, final.estado == COMPLETADO)

    def test_15_lecturas_y_escrituras_simultaneas(self):
        s = self.crear(max_por_hora=1000, max_por_dia=1000)

        def objetivo(i):
            r = s.reclamar(f"ap-{i % 5}")
            s.obtener(f"ap-{i % 5}")
            s.uso_actual()
            if r.iniciado:
                s.completar(r.analisis.id, RESULTADO)
            return s.historial(f"ap-{i % 5}")

        res = self.correr(50, objetivo)
        self.assertTrue(all(t == "ok" for t, _ in res))
        for n in range(5):
            self.assertEqual(s.consultar_estado(f"ap-{n}"), COMPLETADO)
            self.assertEqual(len(s.historial(f"ap-{n}")), 1)


class TestAislamientoEInmutabilidad(Base):
    def test_16_aislamiento_entre_apelaciones(self):
        a1 = self.iniciar("ap-1")
        self.s.completar(a1.id, {"recomendacion": "APROBAR"})
        a2 = self.iniciar("ap-2")
        self.s.fallar(a2.id, "ERROR_PROVEEDOR")
        self.assertEqual(self.s.consultar_estado("ap-1"), COMPLETADO)
        self.assertEqual(self.s.consultar_estado("ap-2"), FALLIDO)
        self.assertEqual(self.s.obtener_resultado("ap-1")["recomendacion"], "APROBAR")
        self.assertIsNone(self.s.obtener_resultado("ap-2"))
        self.assertIsNone(self.s.obtener("ap-3"))
        self.assertEqual(self.s.historial("ap-1")[0].apelacion_id, "ap-1")
        # Un id de análisis de otra apelación no actúa sobre ésta.
        b = self.iniciar("ap-3")
        self.s.completar(b.id, {"recomendacion": "RECHAZAR"})
        self.assertEqual(self.s.obtener_resultado("ap-1")["recomendacion"], "APROBAR")
        self.assertEqual(self.s.obtener_resultado("ap-3")["recomendacion"], "RECHAZAR")

    def test_17_el_resultado_devuelto_es_inmutable(self):
        c = self.completada()
        resultado = self.s.obtener_resultado("ap-1")
        with self.assertRaises(TypeError):
            resultado["recomendacion"] = "RECHAZAR"
        with self.assertRaises(TypeError):
            resultado["nuevo"] = 1
        with self.assertRaises(TypeError):
            del resultado["recomendacion"]
        with self.assertRaises(TypeError):
            resultado["detalle"]["nivel"] = 99
        self.assertIsInstance(resultado["factores"], tuple)
        with self.assertRaises(TypeError):
            resultado["factores"][0] = "x"
        with self.assertRaises(AttributeError):
            resultado["factores"].append("x")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            c.estado = "FALLIDO"
        with self.assertRaises(dataclasses.FrozenInstanceError):
            c.resultado = {}
        self.assertEqual(descongelar(self.s.obtener_resultado("ap-1")), RESULTADO)

    def test_17_modificar_la_entrada_original_no_afecta_al_almacen(self):
        entrada = copy.deepcopy(RESULTADO)
        a = self.iniciar()
        self.s.completar(a.id, entrada)
        entrada["recomendacion"] = "MODIFICADO"
        entrada["factores"].append("intruso")
        entrada["detalle"]["nivel"] = 99
        self.assertEqual(descongelar(self.s.obtener_resultado("ap-1")), RESULTADO)

    def test_17_descongelar_devuelve_copia_independiente(self):
        copia = descongelar(self.s.completar(self.iniciar().id, RESULTADO).resultado)
        copia["recomendacion"] = "X"
        copia["factores"].append("y")
        copia["detalle"]["nivel"] = 0
        self.assertEqual(descongelar(self.s.obtener_resultado("ap-1")), RESULTADO)
        self.assertIsInstance(copia, dict)
        self.assertIsInstance(copia["factores"], list)

    def test_17_historial_es_una_tupla_y_no_expone_la_lista_interna(self):
        self.completada()
        h = self.s.historial("ap-1")
        self.assertIsInstance(h, tuple)
        self.s.reclamar("ap-1", reanalizar=True)
        self.assertEqual(len(h), 1)  # la tupla previa no cambia
        self.assertEqual(len(self.s.historial("ap-1")), 2)
        with self.assertRaises(TypeError):
            self.s.uso_actual()["ultima_hora"] = 0

    def test_17_resultados_invalidos_se_rechazan_sin_cambiar_el_estado(self):
        a = self.iniciar()
        malos = [
            None, [], {}, "texto", 5,
            {"x": object()},
            {"x": {1, 2}},
            {1: "clave-no-texto"},
            {"x": float("nan")},
            {"x": float("inf")},
            {"x": "a" * 2001},
            {"x": "a\x00b"},
            {"x": list(range(51))},
            {f"k{i}": i for i in range(51)},
            {"k" * 65: 1},
            {"": 1},
            {"a": {"b": {"c": {"d": {"e": {"f": {"g": 1}}}}}}},
            {"x": [[i] for i in range(40)] * 20},
        ]
        for malo in malos:
            with self.assertRaises(ResultadoInvalidoError, msg=repr(malo)[:60]):
                self.s.completar(a.id, malo)
        self.assertEqual(self.s.consultar_estado("ap-1"), EN_CURSO)
        self.assertEqual(self.s.completar(a.id, RESULTADO).estado, COMPLETADO)


class TestSinDatosSensibles(Base):
    def test_18_claves_prohibidas_en_el_resultado(self):
        a = self.iniciar()
        prohibidas = [
            "comentario", "Comentario", "motivo", "motivo_apelacion", "session_id",
            "token", "api_key", "ANTHROPIC_API_KEY", "authorization", "secret",
            "password", "cookie", "razonamiento", "reasoning", "thinking",
            "chain_of_thought", "bearer_token", "id_sesion",
        ]
        for clave in prohibidas:
            for resultado in ({clave: "x"}, {"ok": {"anidado": [{clave: 1}]}}):
                with self.assertRaises(ResultadoInvalidoError, msg=clave):
                    self.s.completar(a.id, resultado)
        self.assertEqual(self.s.consultar_estado("ap-1"), EN_CURSO)

    def test_18_valores_que_parecen_secretos(self):
        a = self.iniciar()
        for valor in ("sk-ant-api03-abc", "Bearer abcdef", "usa SK-ANT-xyz aquí"):
            with self.assertRaises(ResultadoInvalidoError, msg=valor):
                self.s.completar(a.id, {"nota": valor})
            with self.assertRaises(ResultadoInvalidoError):
                self.s.completar(a.id, {"nota": [valor]})

    def test_18_el_estado_interno_solo_contiene_metadatos_y_resultado(self):
        a = self.iniciar("ap-1")
        self.s.completar(a.id, RESULTADO)
        b = self.iniciar("ap-2")
        self.s.fallar(b.id, "ERROR_PROVEEDOR")
        campos = {f.name for f in dataclasses.fields(self.s.obtener("ap-1"))}
        self.assertEqual(
            campos,
            {"id", "apelacion_id", "estado", "intento", "es_reanalisis",
             "fecha_inicio", "fecha_fin", "duracion_segundos", "codigo_error",
             "resultado"},
        )
        volcado = json.dumps(
            [{f.name: descongelar(getattr(x, f.name)) for f in dataclasses.fields(x)}
             for x in self.s.historial("ap-1") + self.s.historial("ap-2")],
            default=str,
        ).casefold()
        for prohibido in ("comentario", "motivo", "session", "token", "sk-ant",
                          "api_key", "excep", "traceback"):
            self.assertNotIn(prohibido, volcado)

    def test_18_los_mensajes_de_error_no_reflejan_datos_del_cliente(self):
        casos = [
            lambda: self.s.reclamar("x" * 150),
            lambda: self.s.completar("id-secreto-123", RESULTADO),
            lambda: self.s.fallar(self.iniciar("ap-1").id, "Connection refused sk-ant-zzz"),
            lambda: self.s.completar(self.s.obtener("ap-1").id, {"comentario": "texto-privado-77"}),
        ]
        for caso in casos:
            with self.assertRaises(Exception) as c:
                caso()
            texto = str(c.exception)
            for dato in ("id-secreto-123", "sk-ant-zzz", "texto-privado-77", "xxxx"):
                self.assertNotIn(dato, texto)

    def test_18_sin_acceso_a_la_red(self):
        error = AssertionError("acceso a la red")
        with patch.object(socket, "socket", side_effect=error), patch.object(
            socket, "create_connection", side_effect=error
        ), patch.object(socket, "getaddrinfo", side_effect=error):
            self.completada()
            self.s.reclamar("ap-1", reanalizar=True)


class TestNoAlteraOtrosStores(Base):
    def snapshot(self):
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

    def test_19_ninguna_operacion_altera_moderacion_incidentes_ni_apelaciones(self):
        self.ms = ModerationStore()
        self.inc = IncidentesStore()
        self.ap = ApelacionesStore(self.ms, self.inc)
        fin = self.ms.aplicar_restriccion("s1", 30)
        self.ms.registrar_infraccion("s1")
        self.ms.registrar_advertencia_vulgaridad("s1")
        incidente = self.inc.registrar(
            "s1",
            {"comentario": "texto", "categoria_predicha": "OFG",
             "probabilidades": {"OFG": 0.9}, "margen": 0.5},
            {"infracciones": 2, "estado": "RESTRINGIDO", "duracion_minutos": 30,
             "fecha_fin": fin.isoformat(), "tipo_infraccion": "DIRECTA"},
        )
        apelacion = self.ap.crear("s1", incidente.id, "motivo")
        antes = self.snapshot()

        s = self.crear(max_por_hora=50, max_por_dia=50, max_por_apelacion=3)
        a = s.reclamar(apelacion.id).analisis  # usa el id solo como clave
        s.completar(a.id, RESULTADO)
        s.reclamar(apelacion.id)
        r = s.reclamar(apelacion.id, reanalizar=True)
        s.fallar(r.analisis.id)
        r = s.reclamar(apelacion.id, reanalizar=True)
        self.reloj.avanzar(seconds=500)  # vence
        s.obtener(apelacion.id)
        s.historial(apelacion.id)
        s.obtener_resultado(apelacion.id)
        with self.assertRaises(Exception):
            s.reclamar(apelacion.id, reanalizar=True)  # límite por apelación

        self.assertEqual(self.snapshot(), antes)
        self.assertEqual(self.ap._por_id[apelacion.id].estado, "PENDIENTE")
        self.assertIsNotNone(self.ms.restricciones.get("s1"))
        self.assertEqual(self.ms.obtener_infracciones("s1"), 1)

    def test_19_el_almacen_no_guarda_referencias_a_otros_stores(self):
        stores = (ApelacionesStore, IncidentesStore, ModerationStore)
        for valor in vars(self.s).values():
            self.assertNotIsInstance(valor, stores)

    def test_19_guardas_estaticas_del_modulo(self):
        ruta = RAIZ / "api" / "analisis_store.py"
        texto = ruta.read_text(encoding="utf-8")
        arbol = ast.parse(texto)
        prohibidos = {
            "anthropic", "httpx", "requests", "urllib", "urllib3", "socket", "http",
            "os", "subprocess", "dotenv", "asyncio", "sched", "time",
        }
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Import):
                nombres = [a.name for a in nodo.names]
            elif isinstance(nodo, ast.ImportFrom):
                nombres = [nodo.module or ""]
            else:
                nombres = []
            for nombre in nombres:
                self.assertFalse(nombre.startswith("api."), nombre)
                self.assertNotIn(nombre.split(".")[0], prohibidos, nombre)
            if isinstance(nodo, ast.Attribute):
                self.assertNotIn(nodo.attr, {"Thread", "Timer", "sleep", "environ", "getenv"})
        for patron in ("os.environ", "getenv", "load_dotenv", "Timer(", "Thread("):
            self.assertNotIn(patron, texto)


class TestDescartar(unittest.TestCase):
    """Un intento rechazado ANTES de contactar al proveedor no deja rastro."""

    def setUp(self):
        self.reloj = Reloj()
        self.s = AnalisisStore(reloj=self.reloj, max_por_hora=2, max_por_apelacion=1)

    def test_descartar_no_consume_intento_ni_cupo_ni_deja_en_curso(self):
        r = self.s.reclamar("ap-1")
        self.assertEqual(self.s.uso_actual()["ultima_hora"], 1)
        self.s.descartar(r.analisis.id)
        self.assertIsNone(self.s.obtener("ap-1"))
        self.assertEqual(self.s.historial("ap-1"), ())
        self.assertEqual(dict(self.s.uso_actual()), {"ultima_hora": 0, "ultimo_dia": 0})
        # El cupo por apelación (1) sigue intacto: se puede reclamar de nuevo.
        otro = self.s.reclamar("ap-1")
        self.assertEqual(otro.analisis.intento, 1)
        self.assertNotEqual(otro.analisis.id, r.analisis.id)

    def test_solo_se_descarta_lo_que_esta_en_curso(self):
        r = self.s.reclamar("ap-2")
        self.s.completar(r.analisis.id, RESULTADO)
        with self.assertRaises(AnalisisNoEnCursoError):
            self.s.descartar(r.analisis.id)
        self.assertEqual(len(self.s.historial("ap-2")), 1)
        r3 = self.s.reclamar("ap-3")
        self.s.fallar(r3.analisis.id, "ERROR_CLIENTE_LLM")  # un fallo REAL sí consume intento
        with self.assertRaises(AnalisisNoEnCursoError):
            self.s.descartar(r3.analisis.id)
        self.assertEqual(self.s.obtener("ap-3").estado, FALLIDO)
        with self.assertRaises(AnalisisNoEncontradoError):
            self.s.descartar("no-existe")
        with self.assertRaises(AnalisisNoEncontradoError):
            self.s.descartar(None)

    def test_descartar_dos_veces_falla_y_no_afecta_a_otros_intentos(self):
        a = self.s.reclamar("ap-4")
        self.s.completar(a.analisis.id, RESULTADO)
        b = self.s.reclamar("ap-5")
        self.s.descartar(b.analisis.id)
        with self.assertRaises(AnalisisNoEncontradoError):
            self.s.descartar(b.analisis.id)
        self.assertEqual(self.s.obtener("ap-4").estado, COMPLETADO)
        self.assertEqual(self.s.uso_actual()["ultima_hora"], 1)

    def test_descartar_es_atomico_ante_concurrencia(self):
        s = AnalisisStore(reloj=self.reloj, max_por_hora=100, max_por_dia=100, max_por_apelacion=5)
        ids = [s.reclamar(f"ap-{n}").analisis.id for n in range(20)]
        barrera = threading.Barrier(40)
        resultados = []

        def trabajo(analisis_id):
            barrera.wait(timeout=10)
            try:
                s.descartar(analisis_id)
                resultados.append("ok")
            except AnalisisNoEncontradoError:
                resultados.append("no")

        hilos = [threading.Thread(target=trabajo, args=(i,)) for i in ids * 2]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(timeout=20)
        self.assertEqual((resultados.count("ok"), resultados.count("no")), (20, 20))
        self.assertEqual(dict(s.uso_actual()), {"ultima_hora": 0, "ultimo_dia": 0})
        self.assertTrue(all(s.obtener(f"ap-{n}") is None for n in range(20)))


if __name__ == "__main__":
    unittest.main()
