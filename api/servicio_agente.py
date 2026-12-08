"""Servicio que integra el agente de apelaciones con la API (Etapa 2D).

Responsabilidades (las rutas HTTP validan token, existencia y estado de la
apelación; este servicio coordina el resto):
  * Construir, para una apelación YA validada por el servidor, la fuente de
    solo lectura de la Etapa 2A conectada al clasificador original
    (``analizar_comentario``, inyectado: aquí no se importa ni se
    reimplementa) y ejecutar el agente.
  * Proteger el costo del triaje con un limitador de frecuencia que se
    consume SOLO justo antes de cada llamada real de triaje al modelo.
  * Orden correcto (2D.1): con texto, el triaje decide SIEMPRE primero; solo
    si la decisión es ANALIZAR se consulta el almacén de análisis (que puede
    servir un resultado en caché o rechazar por análisis en curso). Un
    resultado guardado nunca sustituye la decisión de una solicitud nueva.
  * Orientación a usuarios (``orientar``): solo triaje, con limitador propio
    por sesión y global; nunca crea apelaciones ni usa el almacén de análisis.

El servicio no recibe ni usa ninguna operación de aprobar, rechazar o
levantar restricciones: solo lee stores a través de la fuente de la 2A.

Cliente LLM: hasta la Etapa 2E no existe un proveedor real; sin cliente el
servicio queda NO disponible y la API responde 503 (fallo cerrado).
"""

from __future__ import annotations

import hashlib
import logging
from typing import Callable, Optional

from api.agente import (
    AgenteApelaciones,
    ClienteLLM,
    ConfigAgente,
    RespuestaAgente,
    SolicitudAgente,
    construir_fuente,
)
from api.analisis_store import AnalisisStore
from api.config import ConfiguracionError, cargar_limites_analisis
from api.apelaciones_store import Apelacion
from api.incidentes_store import incidentes_store as _incidentes_global
from api.limitador_frecuencia import LimitadorFrecuencia
from api.moderation_store import moderation_store as _moderation_global

logger = logging.getLogger(__name__)


class AgenteNoDisponibleError(Exception):
    """No hay un cliente LLM configurado."""


class ServicioAgente:
    def __init__(
        self,
        *,
        incidentes,
        moderacion,
        analisis: AnalisisStore,
        clasificador: Callable[[str], dict],
        cliente: Optional[ClienteLLM] = None,
        limitador: Optional[LimitadorFrecuencia] = None,
        limitador_usuarios: Optional[LimitadorFrecuencia] = None,
        config: Optional[ConfigAgente] = None,
    ) -> None:
        if not isinstance(analisis, AnalisisStore):
            raise TypeError("analisis debe ser un AnalisisStore.")
        if not callable(clasificador):
            raise TypeError("clasificador debe ser invocable.")
        if cliente is not None and not isinstance(cliente, ClienteLLM):
            raise TypeError("cliente debe ser un ClienteLLM o None.")
        self._incidentes = incidentes
        self._moderacion = moderacion
        self._analisis = analisis
        self._clasificador = clasificador
        self._cliente = cliente
        self._limitador = limitador or LimitadorFrecuencia()
        # Límites por clave (sesión / moderador) independientes, pero UN solo
        # techo global de triaje compartido (el del limitador de moderadores).
        self._limitador_usuarios = limitador_usuarios or LimitadorFrecuencia()
        self._limitador_usuarios.compartir_global_de(self._limitador)
        self._config = config

    @property
    def disponible(self) -> bool:
        return self._cliente is not None

    def uso_proveedor(self) -> Optional[dict]:
        """Contadores del proveedor real (None si el cliente no los lleva)."""
        control = getattr(self._cliente, "control", None)
        return control.instantanea() if control is not None else None

    def origen_modelo(self) -> dict:
        """Proveedor y modelo del cliente, para la auditoría (sin secretos)."""
        proveedor = getattr(self._cliente, "proveedor", None)
        modelo = getattr(self._cliente, "modelo", None)
        return {
            "proveedor": proveedor if isinstance(proveedor, str) else None,
            "modelo": modelo if isinstance(modelo, str) else None,
        }

    @property
    def clasificador(self) -> Callable[[str], dict]:
        return self._clasificador

    @property
    def analisis(self) -> AnalisisStore:
        return self._analisis

    # ------------------------------------------------------------------
    def atender(
        self,
        apelacion: Optional[Apelacion],
        texto: str,
        *,
        moderador_id: str,
        reanalizar: bool = False,
    ) -> RespuestaAgente:
        """Atiende la solicitud de un moderador ya autenticado.

        ``apelacion`` la resolvió el servidor desde la ruta (None = no hay
        apelación seleccionada). Lanza los errores del almacén de análisis
        (AnalisisEnCursoError, LimiteAnalisisError), LimiteFrecuenciaError,
        TriajeFallidoError y AgenteNoDisponibleError; el análisis fallido se
        devuelve como resultado (estado FALLIDO), no como excepción.
        """
        if not self.disponible:
            raise AgenteNoDisponibleError("No hay un cliente LLM configurado.")
        if not isinstance(moderador_id, str) or not moderador_id.strip():
            raise ValueError("moderador_id inválido.")

        apelacion_id = None if apelacion is None else apelacion.id

        def proveedor_fuente():
            return construir_fuente(
                apelacion,
                incidentes=self._incidentes,
                moderacion=self._moderacion,
                clasificador=self._clasificador,
            )

        agente = AgenteApelaciones(
            analisis_store=self._analisis,
            cliente=self._cliente.para_solicitud(),  # una vista por solicitud
            config=self._config,
        )
        return agente.atender(
            SolicitudAgente(texto or "", apelacion_id),
            proveedor_fuente,
            reanalizar=reanalizar,
            autorizar_triaje=lambda: self._limitador.consumir(moderador_id),
        )


    # ------------------------------------------------------------------
    def orientar(self, texto: str, *, sesion: Optional[str]) -> RespuestaAgente:
        """Orienta a un usuario (solo triaje). ``sesion`` es el id de sesión
        firmada que resolvió el servidor (None = sin sesión válida: cubo
        anónimo compartido). Nunca se usa un identificador del cuerpo.
        """
        if not self.disponible:
            raise AgenteNoDisponibleError("No hay un cliente LLM configurado.")
        if sesion is None:
            clave = "u:anonimo"
        else:
            clave = "u:" + hashlib.sha256(str(sesion).encode("utf-8")).hexdigest()[:32]
        agente = AgenteApelaciones(
            analisis_store=self._analisis,
            cliente=self._cliente.para_solicitud(),  # una vista por solicitud
            config=self._config,
        )
        return agente.orientar(
            texto, autorizar_triaje=lambda: self._limitador_usuarios.consumir(clave)
        )


# ----------------------------------------------------------------------
# Instancia compartida (la instala api.main)
# ----------------------------------------------------------------------
_servicio: Optional[ServicioAgente] = None


def instalar_servicio_agente(
    *,
    clasificador: Callable[[str], dict],
    cliente: Optional[ClienteLLM] = None,
) -> ServicioAgente:
    """Crea el servicio con los stores globales y lo deja como compartido."""
    global _servicio
    # Cupos globales por hora y por día desde la configuración (por defecto
    # 3 y 10). Si son inválidos se avisa (sin el valor) y se usan los
    # predeterminados de AnalisisStore: nunca se relaja un cupo por error.
    # El cupo por apelación (2) no se toca.
    try:
        limites = cargar_limites_analisis()
        analisis = AnalisisStore(
            max_por_hora=limites.max_por_hora, max_por_dia=limites.max_por_dia
        )
    except ConfiguracionError as error:
        logger.warning(
            "Cupos de análisis del agente inválidos (%s): se usan los predeterminados.",
            error,
        )
        analisis = AnalisisStore()
    _servicio = ServicioAgente(
        incidentes=_incidentes_global,
        moderacion=_moderation_global,
        analisis=analisis,
        clasificador=clasificador,
        cliente=cliente,
    )
    return _servicio


def servicio_agente_global() -> Optional[ServicioAgente]:
    return _servicio
