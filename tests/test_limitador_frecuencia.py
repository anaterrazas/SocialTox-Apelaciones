"""Pruebas del limitador de frecuencia del triaje (reloj controlado, sin sleep)."""

import threading
import unittest
from datetime import datetime, timedelta, timezone

from api.limitador_frecuencia import (
    LIMITE_GLOBAL_POR_HORA,
    LIMITE_POR_HORA,
    LIMITE_POR_MINUTO,
    LimiteFrecuenciaError,
    LimitadorFrecuencia,
)

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


class Reloj:
    def __init__(self):
        self.ahora = T0

    def __call__(self):
        return self.ahora

    def avanzar(self, **kw):
        self.ahora += timedelta(**kw)


class TestLimitador(unittest.TestCase):
    def setUp(self):
        self.reloj = Reloj()

    def crear(self, **kw):
        kw.setdefault("reloj", self.reloj)
        return LimitadorFrecuencia(**kw)

    def test_valores_por_defecto_y_validacion(self):
        lim = LimitadorFrecuencia()
        self.assertEqual((lim._max_minuto, lim._max_hora, lim._max_global), (5, 30, 60))
        for kw in ({"max_por_minuto": 0}, {"max_por_hora": -1}, {"max_global_por_hora": True},
                   {"max_por_minuto": 1.5}, {"max_por_hora": 10**6}, {"reloj": "x"}):
            with self.assertRaises(ValueError, msg=str(kw)):
                LimitadorFrecuencia(**kw)
        for clave in ("", "   ", None, 5, "x" * 101):
            with self.assertRaises(ValueError):
                lim.consumir(clave)
        with self.assertRaises(ValueError):
            LimitadorFrecuencia(reloj=lambda: datetime(2026, 1, 1)).consumir("m")

    def test_limite_por_minuto_y_su_ventana(self):
        lim = self.crear(max_por_minuto=2)
        lim.consumir("m")
        self.reloj.avanzar(seconds=20)
        lim.consumir("m")
        with self.assertRaises(LimiteFrecuenciaError) as c:
            lim.consumir("m")
        self.assertEqual(c.exception.limite, LIMITE_POR_MINUTO)
        self.assertEqual(c.exception.reintentar_despues_segundos, 40)  # el 1.º sale a los 60 s
        self.reloj.avanzar(seconds=39)  # T0 + 59 s
        with self.assertRaises(LimiteFrecuenciaError):
            lim.consumir("m")
        self.reloj.avanzar(seconds=1)  # T0 + 60 s exactos: sale el primero
        lim.consumir("m")
        with self.assertRaises(LimiteFrecuenciaError):  # el segundo (T0+20) sigue dentro
            lim.consumir("m")

    def test_limite_por_hora(self):
        lim = self.crear(max_por_minuto=100, max_por_hora=3)
        for _ in range(3):
            lim.consumir("m")
            self.reloj.avanzar(minutes=10)
        with self.assertRaises(LimiteFrecuenciaError) as c:
            lim.consumir("m")
        self.assertEqual(c.exception.limite, LIMITE_POR_HORA)
        self.assertEqual(c.exception.reintentar_despues_segundos, 30 * 60)
        self.reloj.avanzar(minutes=29, seconds=59)
        with self.assertRaises(LimiteFrecuenciaError):
            lim.consumir("m")
        self.reloj.avanzar(seconds=1)
        lim.consumir("m")

    def test_un_rechazo_no_consume_cupo(self):
        lim = self.crear(max_por_minuto=1)
        lim.consumir("m")
        for _ in range(10):
            with self.assertRaises(LimiteFrecuenciaError):
                lim.consumir("m")
        self.reloj.avanzar(seconds=60)
        lim.consumir("m")  # solo el primero contaba
        self.assertEqual(len(lim._global), 2)

    def test_claves_independientes_y_techo_global(self):
        lim = self.crear(max_por_minuto=2, max_por_hora=10, max_global_por_hora=3)
        lim.consumir("a")
        lim.consumir("a")
        lim.consumir("b")  # otra clave: su propio cupo por minuto
        with self.assertRaises(LimiteFrecuenciaError) as c:
            lim.consumir("c")  # techo global alcanzado
        self.assertEqual(c.exception.limite, LIMITE_GLOBAL_POR_HORA)
        self.reloj.avanzar(hours=1)
        lim.consumir("c")

    def test_orden_minuto_hora_global(self):
        lim = self.crear(max_por_minuto=1, max_por_hora=1, max_global_por_hora=1)
        lim.consumir("m")
        with self.assertRaises(LimiteFrecuenciaError) as c:
            lim.consumir("m")
        self.assertEqual(c.exception.limite, LIMITE_POR_MINUTO)
        self.reloj.avanzar(minutes=2)
        with self.assertRaises(LimiteFrecuenciaError) as c:
            lim.consumir("m")
        self.assertEqual(c.exception.limite, LIMITE_POR_HORA)

    def test_memoria_acotada(self):
        lim = self.crear(max_por_minuto=5, max_por_hora=5, max_global_por_hora=100000)
        for n in range(1100):
            lim.consumir(f"clave-{n}")
        self.reloj.avanzar(hours=2)
        lim.consumir("nueva")
        self.assertLessEqual(len(lim._por_clave), 2)
        self.assertEqual(len(lim._global), 1)

    def test_concurrencia_solo_pasan_los_permitidos(self):
        lim = self.crear(max_por_minuto=5, max_por_hora=100, max_global_por_hora=100)
        barrera = threading.Barrier(40)
        resultados = []

        def trabajo():
            barrera.wait(timeout=10)
            try:
                lim.consumir("m")
                resultados.append("ok")
            except LimiteFrecuenciaError:
                resultados.append("limite")

        hilos = [threading.Thread(target=trabajo) for _ in range(40)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(timeout=20)
        self.assertEqual(resultados.count("ok"), 5)
        self.assertEqual(resultados.count("limite"), 35)


class TestGlobalCompartido(unittest.TestCase):
    def setUp(self):
        self.reloj = Reloj()

    def test_techo_global_compartido_y_claves_separadas(self):
        a = LimitadorFrecuencia(max_por_minuto=2, max_global_por_hora=3, reloj=self.reloj)
        b = LimitadorFrecuencia(max_por_minuto=1, max_global_por_hora=99, reloj=self.reloj)
        b.compartir_global_de(a)
        a.consumir("mod")
        b.consumir("u")
        with self.assertRaises(LimiteFrecuenciaError) as c:
            b.consumir("u")  # su propio límite por minuto (1)
        self.assertEqual(c.exception.limite, LIMITE_POR_MINUTO)
        a.consumir("mod")  # tercero del techo compartido
        for lim, clave in ((a, "mod2"), (b, "u2")):
            with self.assertRaises(LimiteFrecuenciaError) as c:
                lim.consumir(clave)
            self.assertEqual(c.exception.limite, LIMITE_GLOBAL_POR_HORA)
            self.assertGreaterEqual(c.exception.reintentar_despues_segundos, 1)
        self.assertEqual(len(a._global), 3)
        self.reloj.avanzar(hours=1)
        b.consumir("u2")

    def test_concurrencia_entre_dos_limitadores_respeta_el_techo_comun(self):
        a = LimitadorFrecuencia(max_por_minuto=100, max_por_hora=100, max_global_por_hora=10, reloj=self.reloj)
        b = LimitadorFrecuencia(max_por_minuto=100, max_por_hora=100, max_global_por_hora=10, reloj=self.reloj)
        b.compartir_global_de(a)
        barrera = threading.Barrier(60)
        resultados = []

        def trabajo(n):
            lim = a if n % 2 else b
            barrera.wait(timeout=10)
            try:
                lim.consumir(f"k{n}")
                resultados.append("ok")
            except LimiteFrecuenciaError:
                resultados.append("limite")

        hilos = [threading.Thread(target=trabajo, args=(n,)) for n in range(60)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(timeout=20)
        self.assertEqual(resultados.count("ok"), 10)
        self.assertEqual(resultados.count("limite"), 50)
        self.assertEqual(len(a._global), 10)

    def test_validacion(self):
        with self.assertRaises(TypeError):
            LimitadorFrecuencia().compartir_global_de(object())


if __name__ == "__main__":
    unittest.main()
