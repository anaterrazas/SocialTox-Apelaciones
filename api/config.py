"""Configuración centralizada de SocialTOX.

Carga `.env` (python-dotenv) desde la raíz del proyecto sin sobrescribir las
variables ya definidas en el entorno. Los valores se leen en cada llamada, de
modo que cambios de entorno (p. ej. en pruebas) se reflejan de inmediato.

Seguridad:
  - No hay valores por defecto para secretos.
  - Ningún mensaje de error ni log incluye valores de secretos.
  - Sin SOCIALTOX_SESSION_SECRET válido la aplicación no arranca.
  - Sin token/identificador de moderador válidos, el área administrativa
    queda deshabilitada (fallo cerrado: 503).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env", override=False)

VAR_SESSION_SECRET = "SOCIALTOX_SESSION_SECRET"
VAR_MODERATOR_TOKEN = "SOCIALTOX_MODERATOR_TOKEN"
VAR_MODERATOR_ID = "SOCIALTOX_MODERATOR_ID"

LONGITUD_MINIMA_TOKEN = 32
LONGITUD_MINIMA_SECRETO_SESION = 32
PREFIJO_PLACEHOLDER = "cambia-este-"
LONGITUD_MAXIMA_MODERADOR_ID = 100

# Valores de ejemplo de .env.example: nunca se aceptan como configuración.
PLACEHOLDERS = frozenset(
    {
        "cambia-este-token-del-moderador",
        "cambia-este-secreto-de-sesion",
        "tu-llave-de-anthropic-aqui",
    }
)


class ConfiguracionError(RuntimeError):
    """Configuración obligatoria ausente o inválida (sin incluir secretos)."""


def _leer(nombre: str) -> str:
    return (os.environ.get(nombre) or "").strip()


def _es_placeholder(valor: str) -> bool:
    """Valores de ejemplo: los literales conocidos o cualquier valor que
    empiece por "cambia-este-" (sin distinguir mayúsculas)."""
    return valor in PLACEHOLDERS or valor.casefold().startswith(
        PREFIJO_PLACEHOLDER
    )


def obtener_session_secret() -> str:
    """Secreto de firma de cookies.

    Falla si falta, es un placeholder o tiene menos de 32 caracteres.
    """
    valor = _leer(VAR_SESSION_SECRET)
    if len(valor) < LONGITUD_MINIMA_SECRETO_SESION or _es_placeholder(valor):
        raise ConfiguracionError(
            f"Falta {VAR_SESSION_SECRET}, es un valor de ejemplo o tiene "
            f"menos de {LONGITUD_MINIMA_SECRETO_SESION} caracteres. "
            "Defínelo en el archivo .env (ver .env.example) antes de "
            "iniciar el servidor."
        )
    return valor


def obtener_token_moderador() -> Optional[str]:
    """Token del moderador, o None si falta o no es válido."""
    valor = _leer(VAR_MODERATOR_TOKEN)
    if len(valor) < LONGITUD_MINIMA_TOKEN or _es_placeholder(valor):
        return None
    return valor


def obtener_moderador_id() -> Optional[str]:
    """Identificador fijo del moderador (solo desde el servidor)."""
    valor = _leer(VAR_MODERATOR_ID)
    if not valor or len(valor) > LONGITUD_MAXIMA_MODERADOR_ID:
        return None
    return valor


# ----------------------------------------------------------------------
# Sesión de moderador desde el navegador (Etapa 4D)
# ----------------------------------------------------------------------
VAR_MODERATOR_PASSWORD = "SOCIALTOX_MODERATOR_PASSWORD"
LONGITUD_MINIMA_PASSWORD = 16
LONGITUD_MAXIMA_PASSWORD = 256

# Orígenes del frontend autorizados (CORS y validación estricta de Origin en la
# sesión de moderador). Lista cerrada: nunca se admite cualquier origen.
ORIGENES_PERMITIDOS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)


def obtener_password_moderador() -> Optional[str]:
    """Contraseña del formulario de acceso del moderador, o None (fallo cerrado).

    Es una credencial DISTINTA del token Bearer y del secreto de sesión: si
    coincide con cualquiera de ellos se rechaza, para que una filtración de
    uno no entregue el otro.
    """
    valor = _leer(VAR_MODERATOR_PASSWORD)
    if (
        not LONGITUD_MINIMA_PASSWORD <= len(valor) <= LONGITUD_MAXIMA_PASSWORD
        or _es_placeholder(valor)
        or valor == _leer(VAR_MODERATOR_TOKEN)
        or valor == _leer(VAR_SESSION_SECRET)
    ):
        return None
    return valor


# ----------------------------------------------------------------------
# Proveedor LLM (Anthropic) — Etapa 2E. DESHABILITADO por defecto.
# ----------------------------------------------------------------------
VAR_ANTHROPIC_API_KEY = "ANTHROPIC_API_KEY"
VAR_ANTHROPIC_ENABLED = "SOCIALTOX_ANTHROPIC_ENABLED"
VAR_ANTHROPIC_MODEL = "SOCIALTOX_ANTHROPIC_MODEL"
VAR_ANTHROPIC_MAX_OUTPUT = "SOCIALTOX_ANTHROPIC_MAX_OUTPUT_TOKENS"
VAR_ANTHROPIC_MAX_INPUT = "SOCIALTOX_ANTHROPIC_MAX_INPUT_TOKENS"
VAR_ANTHROPIC_TIMEOUT = "SOCIALTOX_ANTHROPIC_TIMEOUT_SECONDS"
VAR_ANTHROPIC_MAX_ANALYSES = "SOCIALTOX_ANTHROPIC_MAX_REAL_ANALYSES"
VAR_ANTHROPIC_MAX_REQUESTS = "SOCIALTOX_ANTHROPIC_MAX_REQUESTS"
VAR_ANTHROPIC_BUDGET = "SOCIALTOX_ANTHROPIC_BUDGET_USD"
VAR_ANTHROPIC_TRIAGE = "SOCIALTOX_ANTHROPIC_TRIAGE_ENABLED"
VAR_ANTHROPIC_EFFORT = "SOCIALTOX_ANTHROPIC_EFFORT"

# Modelo Haiku verificado en la documentación oficial (ver cliente_anthropic).
MODELO_ANTHROPIC_DEFECTO = "claude-haiku-5-5"
_PATRON_MODELO = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
LONGITUD_MINIMA_API_KEY = 20

# Topes del proveedor real POR PROCESO (ControlProveedor), finitos y
# coherentes con los demás límites; son una red de seguridad adicional, no
# sustituyen a ninguno:
#   * AnalisisStore ya limita los análisis a 2 por apelación, 3 por hora y
#     10 por día. 10 análisis reales por proceso = el cupo diario: ningún uso
#     normal de un día lo alcanza antes que el propio AnalisisStore.
#   * Un análisis usa como máximo ConfigAgente.max_iteraciones = 6 solicitudes
#     al modelo (el recordatorio único cabe dentro de esas iteraciones), así
#     que 10 análisis × 6 = 60 solicitudes. El triaje real (desactivado por
#     defecto) añadiría 1 solicitud por análisis con texto.
#   * El presupuesto estimado (SOCIALTOX_ANTHROPIC_BUDGET_USD) sigue aparte.
# Ambos se reinician solo al reiniciar el proceso y siguen siendo
# configurables por entorno dentro de sus rangos (1–50 y 1–1000).
MAX_ANALISIS_REALES_DEFECTO = 10
MAX_SOLICITUDES_DEFECTO = 60


# Cupos GLOBALES de análisis del agente (AnalisisStore, ventanas deslizantes
# de 1 h y 24 h). Configurables para una demostración; por defecto, los mismos
# 3 y 10 que AnalisisStore. El cupo de 2 análisis por apelación NO es
# configurable.
VAR_AGENTE_MAX_POR_HORA = "SOCIALTOX_AGENT_MAX_ANALYSES_PER_HOUR"
VAR_AGENTE_MAX_POR_DIA = "SOCIALTOX_AGENT_MAX_ANALYSES_PER_DAY"
MAX_ANALISIS_POR_HORA_DEFECTO = 3
MAX_ANALISIS_POR_DIA_DEFECTO = 10
RANGO_ANALISIS_POR_HORA = (1, 100)
RANGO_ANALISIS_POR_DIA = (1, 500)


@dataclass(frozen=True)
class LimitesAnalisis:
    """Cupos globales de análisis del agente (sin secretos)."""

    max_por_hora: int
    max_por_dia: int


def cargar_limites_analisis() -> LimitesAnalisis:
    """Lee y valida los cupos por hora y por día del agente.

    Prioridad: variable del sistema > .env > valor por defecto (load_dotenv
    con override=False). Un valor no entero o fuera de rango lanza
    ConfiguracionError (el mensaje nombra la variable, no su valor).
    """
    return LimitesAnalisis(
        max_por_hora=_entero_config(
            VAR_AGENTE_MAX_POR_HORA, MAX_ANALISIS_POR_HORA_DEFECTO, *RANGO_ANALISIS_POR_HORA
        ),
        max_por_dia=_entero_config(
            VAR_AGENTE_MAX_POR_DIA, MAX_ANALISIS_POR_DIA_DEFECTO, *RANGO_ANALISIS_POR_DIA
        ),
    )


@dataclass(frozen=True)
class ConfigAnthropic:
    """Configuración validada del proveedor. NO contiene la clave API."""

    modelo: str
    max_tokens_salida: int
    max_tokens_entrada: int
    timeout_segundos: float
    max_analisis_reales: int
    max_solicitudes: int
    presupuesto_usd: Decimal
    triaje_habilitado: bool
    esfuerzo: str = "medium"


def anthropic_habilitado() -> bool:
    """Solo el valor explícito «true» activa la integración."""
    return _leer(VAR_ANTHROPIC_ENABLED).casefold() == "true"


def obtener_api_key_anthropic() -> Optional[str]:
    """Clave API del proceso, o None si falta o es un valor de ejemplo.

    Nunca se registra ni se incluye en mensajes.
    """
    valor = _leer(VAR_ANTHROPIC_API_KEY)
    if len(valor) < LONGITUD_MINIMA_API_KEY or _es_placeholder(valor):
        return None
    return valor


def _entero_config(nombre: str, defecto: int, minimo: int, maximo: int) -> int:
    texto = _leer(nombre)
    if not texto:
        return defecto
    try:
        valor = int(texto)
    except ValueError:
        raise ConfiguracionError(f"{nombre} debe ser un entero.") from None
    if not minimo <= valor <= maximo:
        raise ConfiguracionError(f"{nombre} debe estar entre {minimo} y {maximo}.")
    return valor


def cargar_config_anthropic() -> ConfigAnthropic:
    """Lee y valida la configuración del proveedor (sin tocar la clave)."""
    modelo = _leer(VAR_ANTHROPIC_MODEL) or MODELO_ANTHROPIC_DEFECTO
    if not _PATRON_MODELO.match(modelo):
        raise ConfiguracionError(f"{VAR_ANTHROPIC_MODEL} tiene un formato inválido.")
    texto_timeout = _leer(VAR_ANTHROPIC_TIMEOUT)
    try:
        timeout = float(texto_timeout) if texto_timeout else 30.0
    except ValueError:
        raise ConfiguracionError(f"{VAR_ANTHROPIC_TIMEOUT} debe ser un número.") from None
    if not 1.0 <= timeout <= 120.0:
        raise ConfiguracionError(f"{VAR_ANTHROPIC_TIMEOUT} debe estar entre 1 y 120.")
    texto_presupuesto = _leer(VAR_ANTHROPIC_BUDGET)
    try:
        presupuesto = Decimal(texto_presupuesto) if texto_presupuesto else Decimal("5")
    except InvalidOperation:
        raise ConfiguracionError(f"{VAR_ANTHROPIC_BUDGET} debe ser un número.") from None
    if not presupuesto.is_finite() or not Decimal("0.01") <= presupuesto <= Decimal("1000"):
        raise ConfiguracionError(f"{VAR_ANTHROPIC_BUDGET} debe estar entre 0.01 y 1000.")
    texto_triaje = _leer(VAR_ANTHROPIC_TRIAGE).casefold()
    if texto_triaje not in ("", "true", "false"):
        raise ConfiguracionError(f"{VAR_ANTHROPIC_TRIAGE} debe ser true o false.")
    esfuerzo = _leer(VAR_ANTHROPIC_EFFORT).casefold() or "medium"
    if esfuerzo not in ("low", "medium", "high"):
        raise ConfiguracionError(f"{VAR_ANTHROPIC_EFFORT} debe ser low, medium o high.")
    return ConfigAnthropic(
        modelo=modelo,
        max_tokens_salida=_entero_config(VAR_ANTHROPIC_MAX_OUTPUT, 1024, 64, 4096),
        max_tokens_entrada=_entero_config(VAR_ANTHROPIC_MAX_INPUT, 40000, 5000, 100000),
        timeout_segundos=timeout,
        max_analisis_reales=_entero_config(
            VAR_ANTHROPIC_MAX_ANALYSES, MAX_ANALISIS_REALES_DEFECTO, 1, 50
        ),
        max_solicitudes=_entero_config(
            VAR_ANTHROPIC_MAX_REQUESTS, MAX_SOLICITUDES_DEFECTO, 1, 1000
        ),
        presupuesto_usd=presupuesto,
        triaje_habilitado=texto_triaje == "true",
        esfuerzo=esfuerzo,
    )
