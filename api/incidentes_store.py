"""Registro en memoria (RAM) de los incidentes de moderación por sesión.

Solo se registran infracciones realmente aplicadas en esa solicitud:
  - tipo_infraccion DIRECTA o POR_REINCIDENCIA, y
  - estado ADVERTENCIA (primera infracción) o RESTRINGIDO con una sanción
    nueva (trae "duracion_minutos").
Quedan fuera: PERMITIDO, ADVERTENCIA_VULGAR, SIN_CLASIFICACION y el caso en
que la sesión ya estaba restringida y no se registró ninguna infracción nueva.

Por privacidad, este módulo no escribe comentarios ni datos personales en logs.
"""

from __future__ import annotations

import copy
import uuid
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from threading import Lock
from typing import Optional

MAX_INCIDENTES_POR_SESION = 50
MAX_LONGITUD_COMENTARIO = 500


@dataclass(frozen=True)
class IncidenteModeracion:
    id: str
    session_id: str
    comentario: str
    categoria: str
    probabilidades: dict
    margen: Optional[float]
    estado_moderacion: str
    tipo_infraccion: str
    numero_infraccion: int
    fecha_fin_restriccion: Optional[datetime]
    fecha_utc: datetime


def _copia(incidente: IncidenteModeracion) -> IncidenteModeracion:
    """Copia independiente (el dict de probabilidades es mutable)."""
    return replace(
        incidente, probabilidades=copy.deepcopy(incidente.probabilidades)
    )


def _es_infraccion_nueva(moderacion: dict) -> bool:
    if moderacion.get("tipo_infraccion") not in ("DIRECTA", "POR_REINCIDENCIA"):
        return False
    estado = moderacion.get("estado")
    if estado == "ADVERTENCIA":
        return True
    # Una restricción nueva trae duracion_minutos; si la sesión ya estaba
    # restringida, procesar_infraccion no lo incluye y no hubo infracción.
    return estado == "RESTRINGIDO" and "duracion_minutos" in moderacion


class IncidentesStore:
    def __init__(self, maximo: int = MAX_INCIDENTES_POR_SESION):
        self._maximo = maximo
        self._lock = Lock()
        self._por_sesion: dict[str, deque] = {}

    def registrar(
        self, session_id, resultado_modelo, moderacion
    ) -> Optional[IncidenteModeracion]:
        """Registra el incidente si hubo una infracción nueva.

        Devuelve una copia del incidente, o None si no correspondía registrar.
        No modifica `resultado_modelo` ni `moderacion`.
        """
        if not _es_infraccion_nueva(moderacion):
            return None

        fecha_fin = moderacion.get("fecha_fin")
        if isinstance(fecha_fin, str):
            fecha_fin = datetime.fromisoformat(fecha_fin)
        if "duracion_minutos" not in moderacion:
            fecha_fin = None

        incidente = IncidenteModeracion(
            id=str(uuid.uuid4()),
            session_id=session_id,
            comentario=str(resultado_modelo.get("comentario", ""))[
                :MAX_LONGITUD_COMENTARIO
            ],
            categoria=resultado_modelo["categoria_predicha"],
            probabilidades=copy.deepcopy(resultado_modelo["probabilidades"]),
            margen=resultado_modelo.get("margen"),
            estado_moderacion=moderacion["estado"],
            tipo_infraccion=moderacion["tipo_infraccion"],
            numero_infraccion=moderacion["infracciones"],
            fecha_fin_restriccion=fecha_fin,
            fecha_utc=datetime.now(timezone.utc),
        )

        with self._lock:
            cola = self._por_sesion.setdefault(
                session_id, deque(maxlen=self._maximo)
            )
            cola.append(incidente)

        return _copia(incidente)

    def historial(self, session_id) -> list[IncidenteModeracion]:
        """Incidentes de la sesión, del más antiguo al más reciente."""
        with self._lock:
            return [_copia(i) for i in self._por_sesion.get(session_id, ())]

    def ultimo_restringido(
        self, session_id
    ) -> Optional[IncidenteModeracion]:
        """Último incidente cuya sanción fue una restricción."""
        with self._lock:
            for incidente in reversed(self._por_sesion.get(session_id, ())):
                if incidente.estado_moderacion == "RESTRINGIDO":
                    return _copia(incidente)
        return None


incidentes_store = IncidentesStore()
