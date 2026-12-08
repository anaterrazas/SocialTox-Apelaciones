"""Interfaz del cliente LLM y cliente SIMULADO (Etapa 2C).

Aquí NO hay ningún cliente real: no se importa Anthropic ni se usa la red (el
adaptador real vive en ``api/cliente_anthropic.py``). La interfaz es mínima para
que cualquier cliente se enchufe al agente sin tocarlo.

Formato de mensajes (compatible en espíritu con el de la API de Claude):
  {"role": "user"|"assistant", "content": str | [bloques]}
  bloques: {"type": "tool_use", "id", "name", "input"}
           {"type": "tool_result", "tool_use_id", "content", "is_error"}
"""

from __future__ import annotations

import copy
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from threading import Lock
from typing import Any, Callable, Mapping, Optional, Sequence, Union


@dataclass(frozen=True)
class BloqueTexto:
    texto: str


@dataclass(frozen=True)
class BloqueUsoHerramienta:
    id: str
    nombre: str
    entrada: Mapping[str, Any]


@dataclass(frozen=True)
class RespuestaLLM:
    contenido: tuple
    motivo_parada: str  # "tool_use" | "end_turn"


# Códigos públicos de fallo del proveedor (seguros: sin detalles ni secretos).
PROVEEDOR_AUTENTICACION = "PROVEEDOR_AUTENTICACION"
PROVEEDOR_LIMITE = "PROVEEDOR_LIMITE_SOLICITUDES"
PROVEEDOR_CONEXION = "PROVEEDOR_CONEXION"
PROVEEDOR_TIMEOUT = "PROVEEDOR_TIMEOUT"
PROVEEDOR_RESPUESTA_INVALIDA = "PROVEEDOR_RESPUESTA_INVALIDA"
PROVEEDOR_ERROR = "PROVEEDOR_ERROR"
PROVEEDOR_NO_CONFIGURADO = "PROVEEDOR_NO_CONFIGURADO"
LIMITE_LLAMADAS_REALES = "LIMITE_LLAMADAS_REALES"
PRESUPUESTO_AGOTADO = "PRESUPUESTO_AGOTADO"
TRIAJE_REAL_DESHABILITADO = "TRIAJE_REAL_DESHABILITADO"
ENTRADA_EXCEDE_LIMITE = "ENTRADA_EXCEDE_LIMITE"
PRECIOS_NO_VERIFICADOS = "PRECIOS_NO_VERIFICADOS"


# Rechazos locales: ocurren ANTES de contactar al proveedor (no se envió nada).
CODIGOS_RECHAZO_PREVIO = frozenset(
    {
        LIMITE_LLAMADAS_REALES,
        PRESUPUESTO_AGOTADO,
        TRIAJE_REAL_DESHABILITADO,
        ENTRADA_EXCEDE_LIMITE,
        PRECIOS_NO_VERIFICADOS,
        PROVEEDOR_NO_CONFIGURADO,
    }
)


class ErrorProveedor(Exception):
    """Fallo del proveedor LLM o rechazo previo a contactarlo.

    ``codigo`` es seguro para almacenar y mostrar; el mensaje es fijo y nunca
    contiene texto del proveedor, claves ni contenido de la solicitud.
    """

    def __init__(self, codigo: str) -> None:
        super().__init__(f"Fallo del proveedor LLM ({codigo}).")
        self.codigo = codigo

    @property
    def rechazo_previo(self) -> bool:
        """True si se rechazó localmente, sin contactar al proveedor."""
        return self.codigo in CODIGOS_RECHAZO_PREVIO


class ClienteLLM(ABC):
    """Contrato que debe cumplir cualquier cliente (simulado o real)."""

    # Etiqueta del proveedor para la auditoría (sin secretos).
    proveedor = "no_identificado"

    def para_solicitud(self) -> "ClienteLLM":
        """Cliente para UNA solicitud HTTP (el servicio lo pide por solicitud).

        Los clientes sin estado por solicitud se devuelven a sí mismos; el
        cliente real devuelve una vista que cuenta cada análisis una sola vez.
        """
        return self

    @abstractmethod
    def crear_mensaje(
        self,
        *,
        sistema: str,
        mensajes: list,
        herramientas: list,
        max_tokens: int,
    ) -> RespuestaLLM:
        """Devuelve la siguiente respuesta del modelo."""


class GuionAgotadoError(RuntimeError):
    """El guion del cliente simulado no tiene más respuestas."""


# Paso del guion: una respuesta, una excepción a lanzar, o una función que
# recibe la llamada (dict) y devuelve una de las dos anteriores.
PasoGuion = Union[RespuestaLLM, BaseException, Callable[[dict], Any], Any]


class ClienteLLMSimulado(ClienteLLM):
    """Cliente determinista e inyectable. Sin red, sin Anthropic, sin créditos.

    Registra copias profundas de cada llamada (``llamadas``) para que las
    pruebas puedan inspeccionar exactamente qué se enviaría a un modelo.
    """

    proveedor = "simulado"

    def __init__(self, guion: Sequence[PasoGuion]) -> None:
        self._guion = list(guion)
        self._llamadas: list = []
        self._lock = Lock()

    @property
    def llamadas(self) -> tuple:
        with self._lock:
            return tuple(copy.deepcopy(self._llamadas))

    @property
    def numero_llamadas(self) -> int:
        with self._lock:
            return len(self._llamadas)

    def crear_mensaje(self, *, sistema, mensajes, herramientas, max_tokens):
        llamada = copy.deepcopy(
            {
                "sistema": sistema,
                "mensajes": mensajes,
                "herramientas": herramientas,
                "max_tokens": max_tokens,
            }
        )
        with self._lock:
            indice = len(self._llamadas)
            self._llamadas.append(llamada)
            paso = self._guion[indice] if indice < len(self._guion) else None
            agotado = indice >= len(self._guion)
        if agotado:
            raise GuionAgotadoError("guion agotado")
        if callable(paso) and not isinstance(paso, (RespuestaLLM, BaseException)):
            paso = paso(copy.deepcopy(llamada))  # fuera del lock
        if isinstance(paso, BaseException):
            raise paso
        return paso


# ----------------------------------------------------------------------
# Constructores de respuestas para guiones de prueba
# ----------------------------------------------------------------------
def respuesta_con_herramientas(
    *usos: tuple, texto: Optional[str] = None, prefijo: str = "toolu"
) -> RespuestaLLM:
    """Respuesta que pide herramientas: usos = (nombre, entrada[, id])."""
    bloques: list = [] if texto is None else [BloqueTexto(texto)]
    for n, uso in enumerate(usos, start=1):
        nombre, entrada = uso[0], uso[1]
        uso_id = uso[2] if len(uso) > 2 else f"{prefijo}_{n}"
        bloques.append(BloqueUsoHerramienta(uso_id, nombre, entrada))
    return RespuestaLLM(contenido=tuple(bloques), motivo_parada="tool_use")


def respuesta_final(contenido: Union[str, Mapping[str, Any]]) -> RespuestaLLM:
    """Respuesta final (texto con el JSON de la recomendación)."""
    texto = contenido if isinstance(contenido, str) else json.dumps(
        contenido, ensure_ascii=False
    )
    return RespuestaLLM(contenido=(BloqueTexto(texto),), motivo_parada="end_turn")
