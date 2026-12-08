"""Selección del cliente LLM del servidor (Etapa 2E).

El cliente real de Anthropic está DESACTIVADO por defecto. Solo se construye
si se cumplen TODAS las condiciones:
  1. SOCIALTOX_ANTHROPIC_ENABLED=true (explícito; una clave sola no activa nada).
  2. ANTHROPIC_API_KEY disponible y que no sea un valor de ejemplo.
  3. Modelo, tiempos y límites válidos (con precios verificados para el modelo;
     sin ellos el control de presupuesto no puede garantizarse y no se activa).
  4. Cupos de llamadas reales disponibles (se comprueban en cada solicitud).

Construir el cliente NO hace ninguna llamada de red: el SDK solo se crea con
``max_retries=0``. Este módulo no se ejecuta al importarse.
"""

from __future__ import annotations

import logging
from typing import Optional

from api.cliente_anthropic import (
    PRECIOS_VERIFICADOS,
    ClienteAnthropic,
    ControlProveedor,
    ParametrosCliente,
)
from api.agente.cliente_llm import ClienteLLM
from api.config import (
    ConfiguracionError,
    anthropic_habilitado,
    cargar_config_anthropic,
    obtener_api_key_anthropic,
)

logger = logging.getLogger(__name__)


def _crear_sdk(api_key: str, timeout: float):
    import anthropic  # perezoso

    # Sin reintentos automáticos: un solo intento por solicitud.
    return anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=0)


def construir_cliente_desde_entorno(fabrica_sdk=_crear_sdk) -> Optional[ClienteLLM]:
    """Cliente real si la configuración lo habilita por completo; si no, None
    (el servidor queda en modo seguro: el agente responde 503)."""
    if not anthropic_habilitado():
        logger.info("Integración con Anthropic desactivada (valor por defecto).")
        return None
    api_key = obtener_api_key_anthropic()
    if api_key is None:
        logger.warning("Anthropic habilitado pero sin clave API válida: integración desactivada.")
        return None
    try:
        config = cargar_config_anthropic()
    except ConfiguracionError as error:
        logger.warning("Configuración de Anthropic inválida (%s): integración desactivada.", error)
        return None
    if config.modelo not in PRECIOS_VERIFICADOS:
        logger.warning(
            "El modelo configurado no tiene precios verificados: integración desactivada."
        )
        return None
    control = ControlProveedor(
        max_analisis=config.max_analisis_reales,
        max_solicitudes=config.max_solicitudes,
        presupuesto_usd=config.presupuesto_usd,
        triaje_habilitado=config.triaje_habilitado,
    )
    sdk = fabrica_sdk(api_key, config.timeout_segundos)
    logger.info(
        "Cliente real de Anthropic configurado (modelo=%s, análisis reales máx=%d, "
        "presupuesto=%s USD).",
        config.modelo,
        config.max_analisis_reales,
        config.presupuesto_usd,
    )
    return ClienteAnthropic(
        sdk=sdk,
        parametros=ParametrosCliente(
            modelo=config.modelo,
            max_tokens_salida=config.max_tokens_salida,
            max_tokens_entrada=config.max_tokens_entrada,
            timeout_segundos=config.timeout_segundos,
            esfuerzo=config.esfuerzo,
        ),
        control=control,
    )
