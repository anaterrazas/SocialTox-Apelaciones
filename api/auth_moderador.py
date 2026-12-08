"""Autorización del área del moderador.

Dos mecanismos, comprobados en este orden:

  1. Token Bearer compartido (sin cambios respecto de etapas anteriores):
     - Cabecera `Authorization: Bearer <token>`. Si la cabecera está presente,
       se usa SOLO este mecanismo (nunca se cae a la cookie).
     - Configuración ausente o inválida -> 503 (fallo cerrado). Token
       incorrecto -> 401.
  2. Sesión de moderador del navegador (Etapa 4D, ver api.sesion_moderador):
     - Cookie `socialtox_moderador` firmada, no caducada y no revocada -> si
       no, 401. Configuración incompleta -> 503.
     - Además exige Origin autorizado y la cabecera X-CSRF-Token de la sesión
       (CSRF) -> si no, 403.

Sin credenciales: 401 si algún mecanismo está configurado; 503 si ninguno.
El identificador del moderador procede solo de la configuración del servidor
(SOCIALTOX_MODERATOR_ID); el cliente no puede aportarlo.
"""

from __future__ import annotations

import secrets
from typing import Optional

from fastapi import Header, HTTPException, Request

from api import config
from api import sesion_moderador as sm


def _no_disponible() -> HTTPException:
    return HTTPException(status_code=503, detail="Servicio no disponible.")


def _no_autorizado() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="No autorizado.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _por_bearer(authorization: str) -> str:
    token_configurado = config.obtener_token_moderador()
    moderador_id = config.obtener_moderador_id()
    if token_configurado is None or moderador_id is None:
        raise _no_disponible()

    esquema, _, credencial = authorization.partition(" ")
    credencial = credencial.strip()
    if esquema.lower() != "bearer" or not credencial:
        raise _no_autorizado()

    # Starlette decodifica las cabeceras como latin-1: se recupera el UTF-8.
    try:
        credencial = credencial.encode("latin-1").decode("utf-8")
    except UnicodeError:
        pass

    # Se comparan bytes: compare_digest con str falla con caracteres no ASCII.
    if not secrets.compare_digest(
        credencial.encode("utf-8"), token_configurado.encode("utf-8")
    ):
        raise _no_autorizado()
    return moderador_id


def _por_cookie(request: Request) -> str:
    cfg = sm.obtener_config_sesion()
    if cfg is None:
        raise _no_disponible()
    sesion = sm.sesion_de_la_peticion(request, cfg)
    if sesion is None:
        raise _no_autorizado()
    if not sm.origen_permitido(request) or not sm.csrf_valido(request, sesion):
        raise HTTPException(status_code=403, detail="Solicitud no permitida.")
    return sesion.moderador_id


def requerir_moderador(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> str:
    """Dependencia FastAPI. Devuelve el identificador del moderador."""
    if authorization:
        return _por_bearer(authorization)
    if request.cookies.get(sm.NOMBRE_COOKIE):
        return _por_cookie(request)
    # Sin credenciales: fallo cerrado si no hay ningún mecanismo configurado.
    bearer_configurado = (
        config.obtener_token_moderador() is not None
        and config.obtener_moderador_id() is not None
    )
    if not bearer_configurado and sm.obtener_config_sesion() is None:
        raise _no_disponible()
    raise _no_autorizado()
