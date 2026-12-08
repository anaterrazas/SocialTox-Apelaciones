"""Agente de apelaciones.

Etapa 2A: herramientas de SOLO LECTURA. Etapa 2C: agente ReAct con cliente
LLM simulado. Este paquete no contiene el cliente de Anthropic ni endpoints
(etapas posteriores). No importa el clasificador: se inyecta.
"""

from api.agente.agente_apelaciones import (
    AgenteApelaciones,
    ConfigAgente,
    RespuestaAgente,
    ResultadoEjecucion,
    SolicitudAgente,
    SolicitudRechazadaError,
    TriajeFallidoError,
)
from api.agente.cliente_llm import ClienteLLM, ClienteLLMSimulado

from api.agente.fuente_apelacion import FuenteApelacion, construir_fuente, crear_registro_apelacion
from api.agente.herramientas import (
    NOMBRES_PERMITIDOS,
    Capacidad,
    ErrorHerramienta,
    Herramienta,
    HerramientaInvalidaError,
    HerramientaNoPermitidaError,
    ParametrosInvalidosError,
    RegistroHerramientas,
)

__all__ = [
    "AgenteApelaciones",
    "ClienteLLM",
    "ClienteLLMSimulado",
    "ConfigAgente",
    "RespuestaAgente",
    "ResultadoEjecucion",
    "SolicitudAgente",
    "SolicitudRechazadaError",
    "TriajeFallidoError",
    "NOMBRES_PERMITIDOS",
    "Capacidad",
    "ErrorHerramienta",
    "FuenteApelacion",
    "Herramienta",
    "HerramientaInvalidaError",
    "HerramientaNoPermitidaError",
    "ParametrosInvalidosError",
    "RegistroHerramientas",
    "construir_fuente",
    "crear_registro_apelacion",
]
