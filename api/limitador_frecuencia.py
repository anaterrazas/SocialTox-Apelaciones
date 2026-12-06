"""Limitador de frecuencia en RAM para las llamadas de triaje del agente.

Protege el costo de la llamada al modelo que se hace ANTES del análisis (el
análisis ya está protegido por AnalisisStore). Ventanas deslizantes por clave
(el identificador del moderador, que sale de la configuración del servidor) y
un techo global. Un único RLock; consumir() comprueba y registra de forma
atómica. Sin hilos ni temporizadores, sin persistencia, reloj inyectable.

Hoy existe un único moderador (token compartido), así que el límite por clave
equivale al global; el techo global queda como defensa si se añadieran más.
"""

from __future__ import annotations

import math
from collections import deque
from datetime import datetime, timedelta, timezone
from threading import RLock
from typing import Callable, Optional

LIMITE_POR_MINUTO = "POR_MINUTO"
LIMITE_POR_HORA = "POR_HORA"
LIMITE_GLOBAL_POR_HORA = "GLOBAL_POR_HORA"

MAX_POR_MINUTO_DEFECTO = 5
MAX_POR_HORA_DEFECTO = 30
MAX_GLOBAL_POR_HORA_DEFECTO = 60

_MINUTO = timedelta(minutes=1)
_HORA = timedelta(hours=1)
_MAX_CLAVES = 1000
_MAX_LONGITUD_CLAVE = 100


class LimiteFrecuenciaError(Exception):
    """Se superó la frecuencia permitida. ``limite`` indica cuál."""

    def __init__(self, limite: str, reintentar_despues_segundos: int) -> None:
        super().__init__(f"Límite de frecuencia alcanzado ({limite}).")
        self.limite = limite
        self.reintentar_despues_segundos = reintentar_despues_segundos


def _entero(nombre: str, valor) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int) or not 1 <= valor <= 100000:
        raise ValueError(f"{nombre} debe ser un entero entre 1 y 100000.")
    return valor


class LimitadorFrecuencia:
    def __init__(
        self,
        *,
        max_por_minuto: int = MAX_POR_MINUTO_DEFECTO,
        max_por_hora: int = MAX_POR_HORA_DEFECTO,
        max_global_por_hora: int = MAX_GLOBAL_POR_HORA_DEFECTO,
        reloj: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._max_minuto = _entero("max_por_minuto", max_por_minuto)
        self._max_hora = _entero("max_por_hora", max_por_hora)
        self._max_global = _entero("max_global_por_hora", max_global_por_hora)
        if reloj is not None and not callable(reloj):
            raise ValueError("reloj debe ser invocable.")
        self._reloj = reloj or (lambda: datetime.now(timezone.utc))
        self._lock = RLock()
        self._por_clave: dict[str, deque] = {}
        self._global: deque = deque()

    def compartir_global_de(self, otro: "LimitadorFrecuencia") -> None:
        """Hace que este limitador use el MISMO contador global que ``otro``.

        Comparten la cola global, su máximo y el lock (así comprobar y
        registrar sigue siendo atómico entre ambos). Los límites por clave
        y sus colas siguen siendo independientes. Debe llamarse al montar el
        servicio, antes de recibir solicitudes.
        """
        if not isinstance(otro, LimitadorFrecuencia):
            raise TypeError("otro debe ser un LimitadorFrecuencia.")
        if otro is self:
            return
        self._lock = otro._lock
        self._global = otro._global
        self._max_global = otro._max_global

    def _ahora(self) -> datetime:
        ahora = self._reloj()
        if not isinstance(ahora, datetime) or ahora.tzinfo is None:
            raise ValueError("El reloj debe devolver datetime con zona horaria.")
        return ahora

    @staticmethod
    def _purgar(cola: deque, limite: datetime) -> None:
        while cola and cola[0] <= limite:
            cola.popleft()

    @staticmethod
    def _espera(marcas: list, maximo: int, ventana: timedelta, ahora: datetime) -> int:
        dentro = sorted(m for m in marcas if m > ahora - ventana)
        libera = dentro[len(dentro) - maximo] + ventana - ahora
        return max(1, math.ceil(libera.total_seconds()))

    def consumir(self, clave: str) -> None:
        """Registra una solicitud de triaje o lanza LimiteFrecuenciaError.

        Una solicitud rechazada no consume cupo.
        """
        if not isinstance(clave, str) or not clave.strip() or len(clave) > _MAX_LONGITUD_CLAVE:
            raise ValueError("Clave inválida.")
        with self._lock:
            ahora = self._ahora()
            self._purgar(self._global, ahora - _HORA)
            self._limpiar_claves(ahora)
            cola = self._por_clave.setdefault(clave, deque())
            self._purgar(cola, ahora - _HORA)

            marcas = list(cola)
            en_minuto = [m for m in marcas if m > ahora - _MINUTO]
            if len(en_minuto) >= self._max_minuto:
                raise LimiteFrecuenciaError(
                    LIMITE_POR_MINUTO, self._espera(marcas, self._max_minuto, _MINUTO, ahora)
                )
            if len(marcas) >= self._max_hora:
                raise LimiteFrecuenciaError(
                    LIMITE_POR_HORA, self._espera(marcas, self._max_hora, _HORA, ahora)
                )
            globales = list(self._global)
            if len(globales) >= self._max_global:
                raise LimiteFrecuenciaError(
                    LIMITE_GLOBAL_POR_HORA, self._espera(globales, self._max_global, _HORA, ahora)
                )
            cola.append(ahora)
            self._global.append(ahora)

    def _limpiar_claves(self, ahora: datetime) -> None:
        """Acota la memoria: descarta claves sin actividad en la última hora."""
        if len(self._por_clave) <= _MAX_CLAVES:
            return
        for clave, cola in list(self._por_clave.items()):
            self._purgar(cola, ahora - _HORA)
            if not cola:
                del self._por_clave[clave]
