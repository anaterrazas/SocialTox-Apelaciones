"""Rutas de la sesión de moderador del navegador (Etapa 4D).

  POST   /api/moderador/sesion  -> login con la contraseña del moderador.
  GET    /api/moderador/sesion  -> estado de la sesión (401 si no hay una válida).
  DELETE /api/moderador/sesion  -> logout: REVOCA la sesión en el servidor.

Login y logout no pueden exigir una sesión previa, así que se protegen así:
  * Origin obligatorio y en la lista cerrada (api.config.ORIGENES_PERMITIDOS);
    sin Origin se rechazan (un cliente fuera del navegador usa el Bearer).
  * Login: cuerpo JSON (un formulario HTML de otro sitio no puede enviarlo
    sin preflight CORS), límite de intentos fallidos y respuestas genéricas.
  * Logout con sesión válida: exige además el token CSRF de esa sesión.

La contraseña y el token Bearer nunca se devuelven ni se registran. La
respuesta del login incluye el token CSRF (no es una credencial por sí solo:
sin la cookie HttpOnly no sirve) para enviarlo en la cabecera X-CSRF-Token.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from api import sesion_moderador as sm
from api.config import LONGITUD_MAXIMA_PASSWORD

logger = logging.getLogger(__name__)

router_sesion_moderador = APIRouter(prefix="/api/moderador/sesion", tags=["moderador"])

_CREDENCIALES_NO_VALIDAS = "Credenciales no válidas."


class SolicitudLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=LONGITUD_MAXIMA_PASSWORD)


def _prohibido() -> HTTPException:
    return HTTPException(status_code=403, detail="Solicitud no permitida.")


def _no_disponible() -> HTTPException:
    return HTTPException(status_code=503, detail="Servicio no disponible.")


def _datos_sesion(sesion: sm.SesionModerador) -> dict:
    return {
        "autenticado": True,
        "moderador_id": sesion.moderador_id,
        "expira": sesion.expira.isoformat(),
        "csrf_token": sesion.csrf,
    }


def _poner_cookie(response: Response, request: Request, valor: str) -> None:
    response.set_cookie(
        sm.NOMBRE_COOKIE,
        valor,
        max_age=int(sm.registro_sesiones.duracion.total_seconds()),
        path=sm.RUTA_COOKIE,
        httponly=True,
        samesite="lax",
        secure=sm.es_https(request),
    )


def _borrar_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        sm.NOMBRE_COOKIE,
        path=sm.RUTA_COOKIE,
        httponly=True,
        samesite="lax",
        secure=sm.es_https(request),
    )


@router_sesion_moderador.post("")
async def iniciar_sesion(request: Request, response: Response):
    # 1. CSRF de login: Origin obligatorio y autorizado; cuerpo JSON.
    if not sm.origen_permitido(request, exigir_origin=True):
        raise _prohibido()
    tipo = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if tipo != "application/json":
        raise HTTPException(status_code=415, detail="Se requiere JSON.")

    # 2. Configuración completa o fallo cerrado.
    cfg = sm.obtener_config_sesion()
    if cfg is None:
        raise _no_disponible()

    # 3. Fuerza bruta: se comprueba ANTES de mirar la contraseña.
    cliente = sm.clave_cliente(request)
    try:
        sm.limitador_login.comprobar(cliente)
    except sm.DemasiadosIntentosError as error:
        raise HTTPException(
            status_code=429,
            detail="Demasiados intentos. Inténtalo más tarde.",
            headers={"Retry-After": str(error.reintentar_despues_segundos)},
        )

    # 4. Cuerpo: cualquier forma inválida cuenta como intento fallido genérico.
    try:
        solicitud = SolicitudLogin.model_validate_json(await request.body())
    except ValueError:
        sm.limitador_login.registrar_fallo(cliente)
        raise HTTPException(status_code=401, detail=_CREDENCIALES_NO_VALIDAS)
    if not sm.password_correcta(solicitud.password, cfg.password):
        sm.limitador_login.registrar_fallo(cliente)
        logger.warning("Intento de acceso de moderador fallido.")
        raise HTTPException(status_code=401, detail=_CREDENCIALES_NO_VALIDAS)

    # 5. Éxito: sesión NUEVA (evita fijación) y se revoca la anterior, si había.
    sm.limitador_login.reiniciar(cliente)
    anterior = sm.sesion_de_la_peticion(request, cfg)
    if anterior is not None:
        sm.registro_sesiones.revocar(anterior.sid)
    sesion = sm.registro_sesiones.crear(cfg.moderador_id)
    _poner_cookie(response, request, sm.firmar_sid(sesion.sid, cfg.secreto))
    response.headers["Cache-Control"] = "no-store"
    return _datos_sesion(sesion)


@router_sesion_moderador.get("")
def estado_sesion(request: Request, response: Response):
    cfg = sm.obtener_config_sesion()
    if cfg is None:
        raise _no_disponible()
    sesion = sm.sesion_de_la_peticion(request, cfg)
    if sesion is None:
        raise HTTPException(
            status_code=401, detail={"autenticado": False, "mensaje": "No hay sesión de moderador."}
        )
    # Devuelve el token CSRF: solo a orígenes autorizados (además del CORS).
    if not sm.origen_permitido(request):
        raise _prohibido()
    response.headers["Cache-Control"] = "no-store"
    return _datos_sesion(sesion)


@router_sesion_moderador.delete("", status_code=204)
def cerrar_sesion(request: Request):
    if not sm.origen_permitido(request, exigir_origin=True):
        raise _prohibido()
    cfg = sm.obtener_config_sesion()
    sesion = sm.sesion_de_la_peticion(request, cfg) if cfg is not None else None
    if sesion is not None:
        if not sm.csrf_valido(request, sesion):
            raise _prohibido()
        sm.registro_sesiones.revocar(sesion.sid)
    respuesta = Response(status_code=204)
    _borrar_cookie(respuesta, request)  # idempotente: sin sesión solo limpia
    return respuesta
