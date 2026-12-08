"""Rutas de apelaciones (usuario y moderador).

No importa `api.main` (evita ciclos). Los stores se inyectan con Depends para
poder sustituirlos en pruebas (app.dependency_overrides).

Usuario: la sesión sale SOLO de la cookie firmada y el incidente apelado lo
decide el servidor (último incidente restringido de esa sesión). El cliente
nunca aporta session_id ni incidente_id; si los envía, se ignoran.

Moderador: protegido por `requerir_moderador`; su identificador sale de la
configuración del servidor, nunca de la petición.

Análisis con el agente (Etapa 2D): POST/GET .../{apelacion_id}/analisis. El
identificador de la apelación sale SOLO de la ruta; la API comprueba token,
existencia (404) y estado PENDIENTE (409) antes de llamar al servicio del
agente. El agente solo recomienda: la decisión la toma el moderador en
POST .../{apelacion_id}/resolucion (api.rutas_resolucion), con justificación
obligatoria. Las antiguas .../aprobar y .../rechazar responden 410 Gone.
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from api.agente.agente_apelaciones import (
    ACCION_ANALIZAR,
    CODIGO_CLASIFICADOR,
    SolicitudRechazadaError,
    TriajeFallidoError,
)
from api.analisis_store import (
    COMPLETADO,
    Analisis,
    AnalisisEnCursoError,
    AnalisisError,
    LimiteAnalisisError,
    descongelar,
)
from api.agente.cliente_llm import (
    LIMITE_LLAMADAS_REALES,
    PRECIOS_NO_VERIFICADOS,
    PRESUPUESTO_AGOTADO,
    PROVEEDOR_AUTENTICACION,
    PROVEEDOR_LIMITE,
    PROVEEDOR_NO_CONFIGURADO,
    TRIAJE_REAL_DESHABILITADO,
)
from api.limitador_frecuencia import LimiteFrecuenciaError
from api.servicio_agente import (
    AgenteNoDisponibleError,
    ServicioAgente,
    servicio_agente_global,
)

from api.apelaciones_store import (
    EXPIRADA,
    PENDIENTE,
    Apelacion,
    ApelacionDuplicadaError,
    ApelacionesStore,
    IdentificadorInvalidoError,
    LimiteApelacionesError,
    MotivoInvalidoError,
    RestriccionNoApelableError,
    apelaciones_store as _apelaciones_global,
)
from api.auditoria_apelaciones import (
    RegistroAuditoria,
    registro_auditoria as _registro_auditoria_global,
)
from api.auth_moderador import requerir_moderador
from api.incidentes_store import (
    IncidentesStore,
    incidentes_store as _incidentes_global,
)

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Dependencias inyectables
# ------------------------------------------------------------------
def obtener_apelaciones_store() -> ApelacionesStore:
    return _apelaciones_global


def obtener_incidentes_store() -> IncidentesStore:
    return _incidentes_global


def obtener_registro_auditoria() -> RegistroAuditoria:
    return _registro_auditoria_global


def obtener_servicio_agente() -> Optional[ServicioAgente]:
    """Servicio del agente instalado por api.main (None si no hay)."""
    return servicio_agente_global()


def session_id_actual(request: Request) -> Optional[str]:
    """session_id de la cookie firmada; no crea sesiones nuevas."""
    valor = request.session.get("session_id")
    return valor if isinstance(valor, str) and valor else None


# ------------------------------------------------------------------
# Serialización
# ------------------------------------------------------------------
def _iso(fecha) -> Optional[str]:
    return fecha.isoformat() if fecha is not None else None


def _dto_usuario(a: Apelacion) -> dict:
    """Vista para el usuario: sin session_id ni moderador_id.

    ``justificacion`` es el texto exacto que registró el moderador al aprobar
    o rechazar; es None mientras está PENDIENTE y en las EXPIRADAS (vencieron
    sin decisión humana). Nunca se inventa.

    En una EXPIRADA, ``fecha_resolucion`` es cuándo el sistema registró la
    expiración; ``fecha_expiracion`` es el momento real (fin de la sanción o
    llegada de la que la reemplazó) y es None si no se conoce con certeza.
    ``motivo_expiracion`` es un código (RESTRICCION_VENCIDA,
    RESTRICCION_REEMPLAZADA o RESTRICCION_NO_VIGENTE). Ambos son None en
    los demás estados.
    """
    expirada = a.estado == EXPIRADA
    return {
        "id": a.id,
        "incidente_id": a.incidente_id,
        "motivo": a.motivo,
        "estado": a.estado,
        "fecha_creacion": _iso(a.fecha_creacion),
        "fecha_resolucion": _iso(a.fecha_resolucion),
        "justificacion": a.justificacion,
        "motivo_expiracion": a.motivo_expiracion if expirada else None,
        "fecha_expiracion": _iso(a.fecha_expiracion) if expirada else None,
    }


def _dto_moderador(a: Apelacion) -> dict:
    datos = _dto_usuario(a)
    # Una EXPIRADA nunca se atribuye a un moderador.
    datos["moderador_id"] = None if a.estado == EXPIRADA else a.moderador_id
    return datos


def _contexto_incidente(a: Apelacion, incidentes: IncidentesStore) -> dict:
    for inc in incidentes.historial(a.session_id):
        if inc.id == a.incidente_id:
            return {
                "disponible": True,
                "comentario": inc.comentario,
                "categoria": inc.categoria,
                "probabilidades": inc.probabilidades,
                "margen": inc.margen,
                "numero_infraccion": inc.numero_infraccion,
                "tipo_infraccion": inc.tipo_infraccion,
                "fecha_fin_restriccion": _iso(inc.fecha_fin_restriccion),
                "fecha_incidente": _iso(inc.fecha_utc),
            }
    return {
        "disponible": False,
        "mensaje": "El incidente ya no está en el historial limitado.",
    }


class SolicitudApelacion(BaseModel):
    # Campos extra (session_id, incidente_id...) se ignoran.
    motivo: str


# ------------------------------------------------------------------
# Rutas de usuario
# ------------------------------------------------------------------
router_usuario = APIRouter(prefix="/api/apelaciones", tags=["apelaciones"])


@router_usuario.post("", status_code=201)
def crear_apelacion(
    solicitud: SolicitudApelacion,
    request: Request,
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
    incidentes: IncidentesStore = Depends(obtener_incidentes_store),
):
    session_id = session_id_actual(request)
    incidente = (
        incidentes.ultimo_restringido(session_id) if session_id else None
    )
    if incidente is None:
        raise HTTPException(
            status_code=409,
            detail="No existe una restricción que se pueda apelar.",
        )

    try:
        apelacion = apelaciones.crear(
            session_id, incidente.id, solicitud.motivo
        )
    except MotivoInvalidoError as error:
        raise HTTPException(status_code=422, detail=str(error))
    except (RestriccionNoApelableError, ApelacionDuplicadaError) as error:
        raise HTTPException(status_code=409, detail=str(error))
    except LimiteApelacionesError as error:
        raise HTTPException(status_code=429, detail=str(error))
    except IdentificadorInvalidoError:
        raise HTTPException(status_code=422, detail="Datos inválidos.")

    return _dto_usuario(apelacion)


@router_usuario.get("")
def historial_apelaciones(
    request: Request,
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
):
    session_id = session_id_actual(request)
    if session_id is None:
        return []
    return [_dto_usuario(a) for a in apelaciones.historial(session_id)]


@router_usuario.get("/{apelacion_id}")
def consultar_apelacion(
    apelacion_id: str,
    request: Request,
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
):
    session_id = session_id_actual(request)
    apelacion = (
        apelaciones.consultar(session_id, apelacion_id)
        if session_id
        else None
    )
    if apelacion is None:
        raise HTTPException(status_code=404, detail="Apelación no encontrada.")
    return _dto_usuario(apelacion)


# ------------------------------------------------------------------
# Rutas de moderador
# ------------------------------------------------------------------
router_moderador = APIRouter(
    prefix="/api/moderador/apelaciones",
    tags=["moderador"],
    dependencies=[Depends(requerir_moderador)],
)


@router_moderador.get("")
def listar_pendientes(
    estado: Optional[Literal["resueltas", "historial"]] = Query(
        None,
        description="Sin valor: PENDIENTES. 'resueltas': solo decisiones humanas, "
        "APROBADAS y RECHAZADAS (100 más recientes; sin EXPIRADAS). 'historial': "
        "todas las que ya no están pendientes, APROBADAS, RECHAZADAS y EXPIRADAS "
        "(100 más recientes).",
    ),
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
):
    if estado == "resueltas":
        return [_dto_moderador(a) for a in apelaciones.listar_resueltas()]
    if estado == "historial":
        return [_dto_moderador(a) for a in apelaciones.listar_historial()]
    return [_dto_moderador(a) for a in apelaciones.listar_pendientes()]


@router_moderador.get("/{apelacion_id}")
def detalle_apelacion(
    apelacion_id: str,
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
    incidentes: IncidentesStore = Depends(obtener_incidentes_store),
):
    apelacion = apelaciones.obtener(apelacion_id)
    if apelacion is None:
        raise HTTPException(status_code=404, detail="Apelación no encontrada.")
    restriccion = apelaciones.restriccion_actual(apelacion_id) or {
        "vigente": False, "fecha_fin": None, "es_la_apelada": False,
    }
    return {
        **_dto_moderador(apelacion),
        "incidente": _contexto_incidente(apelacion, incidentes),
        # Estado ACTUAL de la sesión apelante (no el histórico del incidente):
        # una restricción posterior aparece como vigente y no «la apelada».
        "restriccion_actual": {
            **restriccion,
            "fecha_fin": _iso(restriccion["fecha_fin"]),
        },
    }


# Retiradas en la Etapa 4F: resolvían sin justificación. Siguen registradas
# (y protegidas: primero se autentica) solo para responder 410 Gone e indicar
# la ruta vigente. No leen ni modifican ninguna apelación.
RUTA_RESOLUCION = "POST /api/moderador/apelaciones/{apelacion_id}/resolucion"


def _ruta_retirada() -> HTTPException:
    return HTTPException(
        status_code=410,
        detail={
            "mensaje": "Esta ruta se retiró: toda decisión exige una justificación. "
            "Usa la ruta de resolución.",
            "ruta_vigente": RUTA_RESOLUCION,
            "campos": ["decision", "justificacion", "recomendacion_id"],
        },
    )


@router_moderador.post("/{apelacion_id}/aprobar", deprecated=True, status_code=410)
def aprobar_apelacion(apelacion_id: str):
    raise _ruta_retirada()


@router_moderador.post("/{apelacion_id}/rechazar", deprecated=True, status_code=410)
def rechazar_apelacion(apelacion_id: str):
    raise _ruta_retirada()


# ------------------------------------------------------------------
# Análisis con el agente (solo recomienda; nunca resuelve la apelación)
# ------------------------------------------------------------------
class SolicitudAnalisisAgente(BaseModel):
    # Texto libre opcional del moderador (dato no confiable para el agente).
    texto: str = Field(default="", max_length=1000)
    reanalizar: bool = False


# Código de fallo del agente -> HTTP (por defecto 502: falló el proveedor o su respuesta).
_HTTP_POR_CODIGO_FALLO = {
    CODIGO_CLASIFICADOR: 503,
    # Límites propios antes de contactar al proveedor (sin Retry-After: no son
    # temporales, se reinician con el proceso).
    LIMITE_LLAMADAS_REALES: 429,
    PRESUPUESTO_AGOTADO: 429,
    # Proveedor no habilitado/configurado para esta operación.
    TRIAJE_REAL_DESHABILITADO: 503,
    PROVEEDOR_NO_CONFIGURADO: 503,
    PRECIOS_NO_VERIFICADOS: 503,
    PROVEEDOR_AUTENTICACION: 503,
    PROVEEDOR_LIMITE: 503,
}
_MENSAJE_FALLIDO = "El análisis no pudo completarse. La apelación sigue PENDIENTE."


def _dto_analisis(a: Analisis, con_resultado: bool = True) -> dict:
    datos = {
        "estado": a.estado,
        "intento": a.intento,
        "es_reanalisis": a.es_reanalisis,
        "fecha_inicio": _iso(a.fecha_inicio),
        "fecha_fin": _iso(a.fecha_fin),
        "duracion_segundos": a.duracion_segundos,
        "codigo_error": a.codigo_error,
    }
    if con_resultado:
        datos["resultado"] = descongelar(a.resultado) if a.resultado is not None else None
    return datos  # sin el id interno del análisis


def _con_reintento(codigo: int, detalle: dict, segundos: Optional[int]) -> HTTPException:
    cabeceras = {"Retry-After": str(segundos)} if segundos else None
    return HTTPException(status_code=codigo, detail=detalle, headers=cabeceras)


@router_moderador.post("/{apelacion_id}/analisis")
def analizar_con_agente(
    apelacion_id: str,
    cuerpo: Optional[SolicitudAnalisisAgente] = None,
    moderador_id: str = Depends(requerir_moderador),
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
    servicio: Optional[ServicioAgente] = Depends(obtener_servicio_agente),
):
    cuerpo = cuerpo or SolicitudAnalisisAgente()
    if servicio is None or not servicio.disponible:
        raise HTTPException(status_code=503, detail="El agente no está disponible.")

    apelacion = apelaciones.obtener(apelacion_id)
    if apelacion is None:
        raise HTTPException(status_code=404, detail="Apelación no encontrada.")
    if apelacion.estado != PENDIENTE:
        raise HTTPException(
            status_code=409,
            detail={
                "estado": apelacion.estado,
                "mensaje": "Solo se pueden analizar apelaciones pendientes.",
            },
        )

    try:
        respuesta = servicio.atender(
            apelacion,
            cuerpo.texto,
            moderador_id=moderador_id,
            reanalizar=cuerpo.reanalizar,
        )
    except AgenteNoDisponibleError:
        raise HTTPException(status_code=503, detail="El agente no está disponible.")
    except AnalisisEnCursoError:
        raise HTTPException(
            status_code=409,
            detail={"mensaje": "Ya hay un análisis en curso para esta apelación."},
        )
    except LimiteAnalisisError as error:
        raise _con_reintento(
            429,
            {"limite": error.limite, "mensaje": "Se alcanzó el límite de análisis."},
            error.reintentar_despues_segundos,
        )
    except LimiteFrecuenciaError as error:
        raise _con_reintento(
            429,
            {"limite": error.limite, "mensaje": "Demasiadas solicitudes al agente."},
            error.reintentar_despues_segundos,
        )
    except TriajeFallidoError as error:
        raise HTTPException(
            status_code=_HTTP_POR_CODIGO_FALLO.get(error.codigo, 502),
            detail={"codigo_error": error.codigo, "mensaje": "No se pudo interpretar la solicitud."},
        )
    except SolicitudRechazadaError as error:
        # Rechazada ANTES de contactar al proveedor: sin análisis registrado.
        raise HTTPException(
            status_code=_HTTP_POR_CODIGO_FALLO.get(error.codigo, 503),
            detail={
                "codigo_error": error.codigo,
                "mensaje": "La solicitud se rechazó antes de contactar al proveedor. "
                "No se registró ningún análisis.",
            },
        )
    except AnalisisError:
        raise HTTPException(status_code=404, detail="Apelación no encontrada.")
    except Exception as error:  # nunca se expone el detalle
        logger.error("Fallo inesperado en el análisis (%s)", type(error).__name__)
        raise HTTPException(status_code=500, detail="Error interno.")

    if respuesta.accion != ACCION_ANALIZAR:
        # SOLICITAR_INFORMACION / FUERA_DE_ALCANCE: sin análisis ni cupo.
        return {"accion": respuesta.accion, "mensaje": respuesta.mensaje}

    ejecucion = respuesta.ejecucion
    if ejecucion.estado != COMPLETADO:
        raise HTTPException(
            status_code=_HTTP_POR_CODIGO_FALLO.get(ejecucion.codigo_error, 502),
            detail={
                "estado": ejecucion.estado,
                "codigo_error": ejecucion.codigo_error,
                "mensaje": _MENSAJE_FALLIDO,
                "analisis": _dto_analisis(ejecucion.analisis, con_resultado=False),
            },
        )
    return {
        "accion": ACCION_ANALIZAR,
        "desde_cache": ejecucion.desde_cache,
        "analisis": _dto_analisis(ejecucion.analisis),
    }


@router_moderador.get("/{apelacion_id}/analisis")
def consultar_analisis(
    apelacion_id: str,
    apelaciones: ApelacionesStore = Depends(obtener_apelaciones_store),
    servicio: Optional[ServicioAgente] = Depends(obtener_servicio_agente),
):
    """Estado, resultado vigente y trazas observables de los intentos."""
    if servicio is None:
        raise HTTPException(status_code=503, detail="El agente no está disponible.")
    if apelaciones.obtener(apelacion_id) is None:
        raise HTTPException(status_code=404, detail="Apelación no encontrada.")
    intentos = servicio.analisis.historial(apelacion_id)
    if not intentos:
        raise HTTPException(status_code=404, detail="No hay análisis para esta apelación.")
    resultado = servicio.analisis.obtener_resultado(apelacion_id)
    return {
        "vigente": _dto_analisis(intentos[-1], con_resultado=False),
        "resultado": descongelar(resultado) if resultado is not None else None,
        "intentos": [_dto_analisis(i, con_resultado=False) for i in intentos],
    }


# ------------------------------------------------------------------
# Orientación al usuario (2D.1): solo triaje. No crea ni evalúa apelaciones.
# ------------------------------------------------------------------
class SolicitudOrientacion(BaseModel):
    # Solo el texto. Cualquier otro campo (p. ej. un session_id) se ignora:
    # la identidad sale únicamente de la cookie de sesión firmada.
    texto: str = Field(default="", max_length=1000)


_SIGUIENTE_PASO_APELAR = {
    "ruta": "/api/apelaciones",
    "metodo": "POST",
    "campos": ["motivo"],
}


@router_usuario.post("/orientar")
def orientar_usuario(
    cuerpo: SolicitudOrientacion,
    request: Request,
    servicio: Optional[ServicioAgente] = Depends(obtener_servicio_agente),
):
    if servicio is None or not servicio.disponible:
        raise HTTPException(status_code=503, detail="El agente no está disponible.")
    try:
        respuesta = servicio.orientar(cuerpo.texto, sesion=session_id_actual(request))
    except AgenteNoDisponibleError:
        raise HTTPException(status_code=503, detail="El agente no está disponible.")
    except LimiteFrecuenciaError as error:
        raise _con_reintento(
            429,
            {"limite": error.limite, "mensaje": "Demasiadas solicitudes. Inténtalo más tarde."},
            error.reintentar_despues_segundos,
        )
    except TriajeFallidoError as error:
        raise HTTPException(
            status_code=_HTTP_POR_CODIGO_FALLO.get(error.codigo, 502),
            detail={"codigo_error": error.codigo, "mensaje": "No se pudo interpretar la solicitud."},
        )
    except Exception as error:  # nunca se expone el detalle
        logger.error("Fallo inesperado en la orientación (%s)", type(error).__name__)
        raise HTTPException(status_code=500, detail="Error interno.")
    return {
        "accion": respuesta.accion,
        "mensaje": respuesta.mensaje,
        "siguiente_paso": (
            dict(_SIGUIENTE_PASO_APELAR) if respuesta.accion == ACCION_ANALIZAR else None
        ),
    }


# ------------------------------------------------------------------
# Uso del proveedor LLM (solo moderador; sin secretos ni contenido)
# ------------------------------------------------------------------
router_proveedor = APIRouter(
    prefix="/api/moderador/proveedor-llm",
    tags=["moderador"],
    dependencies=[Depends(requerir_moderador)],
)


@router_proveedor.get("/uso")
def uso_del_proveedor(
    servicio: Optional[ServicioAgente] = Depends(obtener_servicio_agente),
):
    """Contadores locales (RAM) del proveedor real: tokens, errores y costo
    ESTIMADO. No es el costo facturado."""
    uso = servicio.uso_proveedor() if servicio is not None else None
    if uso is None:
        return {"proveedor_real_activo": False}
    return {"proveedor_real_activo": True, **uso}
