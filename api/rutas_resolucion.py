"""Etapa 4F: recomendación asistida por IA y resolución humana de apelaciones.

Human-in-the-Loop:
* POST .../{apelacion_id}/recomendacion ejecuta (o reutiliza desde caché) el
  análisis del agente ReAct existente y lo registra como recomendación
  auditable. NUNCA modifica la apelación: reutiliza tal cual el manejador de
  análisis (mismas comprobaciones, límites, cupos y presupuesto; sin
  reintentos automáticos).
* POST .../{apelacion_id}/resolucion es la ÚNICA vía nueva para resolver: la
  ejecuta el moderador autenticado, con justificación obligatoria. El agente
  no tiene herramientas de escritura ni acceso a esta ruta.

Seguridad: todo el router exige `requerir_moderador` (Bearer, o cookie de
sesión + Origin + X-CSRF-Token). El identificador del moderador sale de la
autenticación y el de la apelación de la ruta; la sesión del usuario la
obtiene el almacén a partir de la apelación. El cuerpo prohíbe campos extra
(un `session_id` enviado por el cliente se rechaza con 422).
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from api.agente.agente_apelaciones import ACCION_ANALIZAR
from api.apelaciones_store import (
    APROBADA,
    RECHAZADA,
    ApelacionesStore,
    ApelacionExpiradaError,
    ApelacionNoEncontradaError,
    ApelacionYaResueltaError,
    IdentificadorInvalidoError,
    JustificacionInvalidaError,
)
from api.auditoria_apelaciones import (
    ORIGEN_RESOLUCION,
    RecomendacionNoValidaError,
    RegistroAuditoria,
    dto_decision,
    dto_recomendacion,
)
from api.auth_moderador import requerir_moderador
from api.rutas_apelaciones import (
    SolicitudAnalisisAgente,
    _dto_moderador,
    analizar_con_agente,
    obtener_apelaciones_store,
    obtener_registro_auditoria,
    obtener_servicio_agente,
)
from api.servicio_agente import ServicioAgente

logger = logging.getLogger(__name__)

router_resolucion = APIRouter(
    prefix="/api/moderador/apelaciones",
    tags=["moderador"],
    dependencies=[Depends(requerir_moderador)],
)

_AGENTE_NO_DISPONIBLE = {
    "mensaje": "La recomendación asistida por IA no está disponible. "
    "Puedes resolver la apelación manualmente.",
    "resolucion_manual_disponible": True,
}


class SolicitudRecomendacion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reanalizar: StrictBool = False


class SolicitudResolucion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["APROBADA", "RECHAZADA"]
    # La longitud y el contenido (no vacío tras strip, <= 1000) los valida
    # el almacén dentro de la misma operación que cambia el estado.
    justificacion: StrictStr
    recomendacion_id: Optional[StrictStr] = Field(default=None, max_length=64)


def _apelacion_o_404(apelaciones: ApelacionesStore, apelacion_id: str):
    apelacion = apelaciones.obtener(apelacion_id)
    if apelacion is None:
        raise HTTPException(status_code=404, detail="Apelación no encontrada.")
    return apelacion


# ------------------------------------------------------------------
# Recomendación (solo lectura sobre la apelación)
# ------------------------------------------------------------------
@router_resolucion.post("/{apelacion_id}/recomendacion")
def recomendar_resolucion(
    apelacion_id: str,
    cuerpo: Optional[SolicitudRecomendacion] = None,
    moderador_id: str = Depends(requerir_moderador),
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
    servicio: Optional[ServicioAgente] = Depends(obtener_servicio_agente),
    registro: RegistroAuditoria = Depends(obtener_registro_auditoria),
):
    cuerpo = cuerpo or SolicitudRecomendacion()
    if servicio is None or not servicio.disponible:
        raise HTTPException(status_code=503, detail=_AGENTE_NO_DISPONIBLE)

    # Mismo flujo que POST .../analisis: 404, 409 si no está PENDIENTE,
    # caché, cupos, límites de frecuencia y presupuesto del proveedor.
    # Texto vacío: análisis directo, sin triaje.
    respuesta = analizar_con_agente(
        apelacion_id,
        SolicitudAnalisisAgente(texto="", reanalizar=cuerpo.reanalizar),
        moderador_id=moderador_id,
        apelaciones=apelaciones,
        servicio=servicio,
    )
    if respuesta.get("accion") != ACCION_ANALIZAR:  # no debería ocurrir
        raise HTTPException(status_code=502, detail="Respuesta inesperada del agente.")

    analisis = respuesta["analisis"]
    resultado = analisis.get("resultado")
    if not isinstance(resultado, dict):
        raise HTTPException(status_code=502, detail="El análisis no produjo un resultado.")

    recomendacion = registro.registrar_recomendacion(
        apelacion_id=apelacion_id,
        clave_analisis=(apelacion_id, analisis["intento"], analisis["fecha_inicio"]),
        resultado=resultado,
        **servicio.origen_modelo(),
    )
    return {
        **dto_recomendacion(recomendacion),
        "desde_cache": respuesta["desde_cache"],
        "apelacion_modificada": False,
    }


@router_resolucion.get("/{apelacion_id}/recomendacion")
def consultar_recomendacion(
    apelacion_id: str,
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
    registro: RegistroAuditoria = Depends(obtener_registro_auditoria),
):
    _apelacion_o_404(apelaciones, apelacion_id)
    recomendaciones = registro.recomendaciones(apelacion_id)
    if not recomendaciones:
        raise HTTPException(status_code=404, detail="No hay recomendaciones para esta apelación.")
    return dto_recomendacion(recomendaciones[-1])


# ------------------------------------------------------------------
# Resolución humana (justificación obligatoria)
# ------------------------------------------------------------------
@router_resolucion.post("/{apelacion_id}/resolucion")
def resolver_con_justificacion(
    apelacion_id: str,
    cuerpo: SolicitudResolucion,
    moderador_id: str = Depends(requerir_moderador),
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
    registro: RegistroAuditoria = Depends(obtener_registro_auditoria),
):
    _apelacion_o_404(apelaciones, apelacion_id)
    try:
        referencia = registro.validar_referencia(cuerpo.recomendacion_id, apelacion_id)
    except RecomendacionNoValidaError as error:
        raise HTTPException(status_code=422, detail=str(error))

    try:
        # Transición atómica en el almacén: re-comprueba PENDIENTE y la
        # vigencia bajo su lock y guarda la justificación en el mismo paso.
        if cuerpo.decision == APROBADA:
            apelacion = apelaciones.aprobar(apelacion_id, moderador_id, cuerpo.justificacion)
        else:
            apelacion = apelaciones.resolver(
                apelacion_id, RECHAZADA, moderador_id, cuerpo.justificacion
            )
    except JustificacionInvalidaError as error:
        raise HTTPException(status_code=422, detail=str(error))
    except (ApelacionNoEncontradaError, IdentificadorInvalidoError):
        raise HTTPException(status_code=404, detail="Apelación no encontrada.")
    except ApelacionExpiradaError as error:
        raise HTTPException(status_code=409, detail={"estado": "EXPIRADA", "mensaje": str(error)})
    except ApelacionYaResueltaError as error:
        raise HTTPException(status_code=409, detail=str(error))

    decision = registro.registrar_decision(
        apelacion_id=apelacion.id,
        decision=apelacion.estado,
        justificacion=apelacion.justificacion,
        moderador_id=moderador_id,
        origen=ORIGEN_RESOLUCION,
        recomendacion=referencia,
        fecha=apelacion.fecha_resolucion,
    )
    logger.info(
        "Apelación resuelta por moderador (estado=%s, con_recomendacion=%s)",
        apelacion.estado,
        referencia is not None,
    )
    return {
        "apelacion": {**_dto_moderador(apelacion), "justificacion": apelacion.justificacion},
        "decision": dto_decision(decision),
    }


@router_resolucion.get("/{apelacion_id}/auditoria")
def consultar_auditoria(
    apelacion_id: str,
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
    registro: RegistroAuditoria = Depends(obtener_registro_auditoria),
):
    """Recomendaciones de la IA y decisiones humanas, por separado."""
    _apelacion_o_404(apelaciones, apelacion_id)
    return {
        "recomendaciones_ia": [dto_recomendacion(r) for r in registro.recomendaciones(apelacion_id)],
        "decisiones_humanas": [dto_decision(d) for d in registro.decisiones(apelacion_id)],
    }
