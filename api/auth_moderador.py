"""Autorización del área del moderador mediante un token Bearer compartido.

  - Cabecera `Authorization: Bearer <token>`; las cookies de sesión NO sirven.
  - Configuración ausente o inválida -> 503 (fallo cerrado), sin detallar el
    motivo. Token ausente o incorrecto -> 401.
  - El identificador del moderador procede solo de la configuración del
    servidor (SOCIALTOX_MODERATOR_ID); el cliente no puede aportarlo.
  - Limitación: no hay límite de intentos contra fuerza bruta (pendiente).
"""

from __future__ import annotations

import secrets
from typing import Optional

from fastapi import Header, HTTPException

from api import config


def requerir_moderador(
    authorization: Optional[str] = Header(default=None),
) -> str:
    """Dependencia FastAPI. Devuelve el identificador del moderador."""
    token_configurado = config.obtener_token_moderador()
    moderador_id = config.obtener_moderador_id()

    if token_configurado is None or moderador_id is None:
        raise HTTPException(
            status_code=503, detail="Servicio no disponible."
        )

    no_autorizado = HTTPException(
        status_code=401,
        detail="No autorizado.",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if not authorization:
        raise no_autorizado

    esquema, _, credencial = authorization.partition(" ")
    credencial = credencial.strip()
    if esquema.lower() != "bearer" or not credencial:
        raise no_autorizado

    # Starlette decodifica las cabeceras como latin-1: se recupera el UTF-8.
    try:
        credencial = credencial.encode("latin-1").decode("utf-8")
    except UnicodeError:
        pass

    # Se comparan bytes: compare_digest con str falla con caracteres no ASCII.
    if not secrets.compare_digest(
        credencial.encode("utf-8"), token_configurado.encode("utf-8")
    ):
        raise no_autorizado

    return moderador_id
