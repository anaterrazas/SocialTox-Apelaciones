"""Contrato y registro de herramientas del agente (patrón Tool Use).

Adaptado conceptualmente de `comun/herramientas.py` del proyecto de patrones
(sin importarlo ni modificarlo), con una diferencia de seguridad: el registro
solo admite herramientas de SOLO LECTURA incluidas en una lista blanca fija.

Defensas (en capas; ninguna sustituye a las demás):
  1. Lista blanca de nombres (NOMBRES_PERMITIDOS). Añadir una herramienta
     exige editarla de forma deliberada.
  2. Capacidad declarada: solo Capacidad.LECTURA.
  3. Lista negra de fragmentos de nombre (aprobar, levantar, registrar...).
  4. Rechazo de funciones que referencian directamente un store (método
     enlazado, partial, cierre o valor por defecto). Es una comprobación
     superficial: no puede demostrar pureza. La garantía real es
     arquitectónica: las herramientas operan sobre una instantánea inmutable
     y no conservan referencias a ningún store.
  5. Los argumentos se validan contra el esquema declarado; las herramientas
     de la Etapa 2A no admiten ninguno.

Los errores no detienen al agente: vuelven como texto. Los mensajes nunca
incluyen valores de argumentos ni detalles de excepciones inesperadas.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from functools import partial
from typing import Any, Callable, Mapping, Optional, Sequence

from pydantic import BaseModel

from api.apelaciones_store import ApelacionesStore
from api.incidentes_store import IncidentesStore
from api.moderation_store import ModerationStore

logger = logging.getLogger(__name__)

NOMBRES_PERMITIDOS = frozenset(
    {
        "obtener_apelacion",
        "obtener_incidente",
        "obtener_clasificacion_original",
        "obtener_historial_sesion",
        "reevaluar_comentario",
        "consultar_politica_sancion",
    }
)

# Fragmentos que delatan una operación de escritura o administrativa.
FRAGMENTOS_PROHIBIDOS = (
    "aprobar",
    "rechazar",
    "resolver",
    "levantar",
    "desbloquear",
    "registrar",
    "crear",
    "modificar",
    "actualizar",
    "eliminar",
    "borrar",
    "escribir",
    "reiniciar",
    "aplicar",
    "sancionar",
)

_STORES = (ApelacionesStore, IncidentesStore, ModerationStore)
_PATRON_NOMBRE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
# Cabe el historial completo (50 incidentes) con holgura.
MAX_RESULTADO_CARACTERES = 20000
MAX_DESCRIPCION = 500


class Capacidad(Enum):
    LECTURA = "lectura"
    ESCRITURA = "escritura"
    ADMINISTRACION = "administracion"


class ErrorHerramienta(Exception):
    """Error con mensaje seguro (apto para devolverse al modelo)."""


class HerramientaInvalidaError(ErrorHerramienta):
    pass


class HerramientaNoPermitidaError(ErrorHerramienta):
    pass


# Códigos de error de herramienta (los ve el servidor en la traza; nunca
# incluyen valores aportados por el modelo).
ERROR_ARGUMENTOS_NO_ADMITIDOS = "ARGUMENTOS_NO_ADMITIDOS"
ERROR_ARGUMENTOS_INVALIDOS = "ARGUMENTOS_INVALIDOS"
ERROR_HERRAMIENTA_DESCONOCIDA = "HERRAMIENTA_DESCONOCIDA"
ERROR_EJECUCION = "ERROR_EJECUCION"

_PATRON_NOMBRE_ARGUMENTO = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")
MAX_ARGUMENTOS_REGISTRADOS = 5


def nombres_seguros(nombres: Any) -> tuple:
    """Nombres de argumentos aptos para la traza: solo identificadores simples
    (máx. 5). Nunca valores; cualquier otra clave se descarta."""
    seguros = []
    for nombre in nombres:
        if isinstance(nombre, str) and _PATRON_NOMBRE_ARGUMENTO.match(nombre):
            seguros.append(nombre)
        if len(seguros) >= MAX_ARGUMENTOS_REGISTRADOS:
            break
    return tuple(seguros)


def contar_descartados(nombres: Any) -> int:
    """Cuántos nombres rechazados NO son aptos para la traza (ver
    nombres_seguros). Solo un número: sin nombres ni valores."""
    return sum(
        1
        for nombre in nombres
        if not (isinstance(nombre, str) and _PATRON_NOMBRE_ARGUMENTO.match(nombre))
    )


class ParametrosInvalidosError(ErrorHerramienta):
    """Argumentos rechazados. ``argumentos`` son solo NOMBRES (nunca valores)."""

    def __init__(self, mensaje: str, *, codigo: str = "", argumentos: Sequence = ()) -> None:
        super().__init__(mensaje)
        self.codigo = codigo or ERROR_ARGUMENTOS_INVALIDOS
        self.argumentos = tuple(argumentos)
    pass


def _etiqueta(texto: Any, maximo: int = 40) -> str:
    """Representación corta y segura de un nombre aportado por el modelo."""
    texto = "".join(c if c.isprintable() else "?" for c in str(texto))
    return texto if len(texto) <= maximo else texto[: maximo - 1] + "…"


@dataclass(frozen=True)
class Herramienta:
    nombre: str
    descripcion: str
    funcion: Callable[..., Any]
    parametros: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    requeridos: Sequence[str] = ()
    capacidad: Capacidad = Capacidad.LECTURA

    def __post_init__(self) -> None:
        if not isinstance(self.nombre, str) or not _PATRON_NOMBRE.match(self.nombre):
            raise HerramientaInvalidaError("Nombre de herramienta inválido.")
        if (
            not isinstance(self.descripcion, str)
            or not self.descripcion.strip()
            or len(self.descripcion) > MAX_DESCRIPCION
        ):
            raise HerramientaInvalidaError("Descripción de herramienta inválida.")
        if not callable(self.funcion):
            raise HerramientaInvalidaError("La herramienta necesita una función.")
        if not isinstance(self.capacidad, Capacidad):
            raise HerramientaInvalidaError("Capacidad inválida.")
        for nombre in self.parametros:
            if not isinstance(nombre, str) or not _PATRON_NOMBRE.match(nombre):
                raise HerramientaInvalidaError("Nombre de parámetro inválido.")
        desconocidos = set(self.requeridos) - set(self.parametros)
        if desconocidos:
            raise HerramientaInvalidaError("Parámetro requerido no declarado.")

    def a_api(self) -> dict:
        """Definición en formato JSON Schema (sin propiedades adicionales).

        ``strict: True`` (strict tool use de Anthropic, sin cabecera beta):
        el proveedor garantiza que la entrada de cada llamada valida
        exactamente contra ``input_schema``; para las herramientas sin
        parámetros eso significa ``{}``. Es una garantía ADICIONAL: el
        servidor sigue validando la entrada en ``_validar`` (nunca se confía
        solo en el proveedor).
        """
        return {
            "name": self.nombre,
            "description": self.descripcion,
            "strict": True,
            "input_schema": {
                "type": "object",
                "properties": {k: dict(v) for k, v in self.parametros.items()},
                "required": list(self.requeridos),
                "additionalProperties": False,
            },
        }

    def _validar(self, entrada: Any) -> dict:
        if not isinstance(entrada, Mapping):
            raise ParametrosInvalidosError("Los argumentos deben ser un objeto.")
        if not self.parametros:
            if entrada:
                raise ParametrosInvalidosError(
                    f"La herramienta '{self.nombre}' no admite argumentos: "
                    "vuelve a llamarla con un objeto vacío {}.",
                    codigo=ERROR_ARGUMENTOS_NO_ADMITIDOS,
                    argumentos=sorted(entrada, key=str),
                )
            return {}

        extra = sorted(set(entrada) - set(self.parametros), key=str)
        if extra:
            raise ParametrosInvalidosError(
                "Argumentos no admitidos: "
                + ", ".join(_etiqueta(e) for e in extra[:5])
                + ".",
                codigo=ERROR_ARGUMENTOS_NO_ADMITIDOS,
                argumentos=extra,
            )
        faltan = [n for n in self.requeridos if n not in entrada]
        if faltan:
            raise ParametrosInvalidosError(
                "Faltan argumentos requeridos: " + ", ".join(faltan) + "."
            )
        for nombre, valor in entrada.items():
            self._validar_valor(nombre, valor, self.parametros[nombre])
        return dict(entrada)

    @staticmethod
    def _validar_valor(nombre: str, valor: Any, esquema: Mapping[str, Any]) -> None:
        tipo = esquema.get("type")
        if tipo == "string":
            if not isinstance(valor, str):
                raise ParametrosInvalidosError(f"'{nombre}' debe ser texto.")
            if len(valor) > int(esquema.get("maxLength", 200)):
                raise ParametrosInvalidosError(f"'{nombre}' es demasiado largo.")
        elif tipo == "integer":
            if isinstance(valor, bool) or not isinstance(valor, int):
                raise ParametrosInvalidosError(f"'{nombre}' debe ser entero.")
        elif tipo == "number":
            if isinstance(valor, bool) or not isinstance(valor, (int, float)):
                raise ParametrosInvalidosError(f"'{nombre}' debe ser numérico.")
        elif tipo == "boolean":
            if not isinstance(valor, bool):
                raise ParametrosInvalidosError(f"'{nombre}' debe ser booleano.")
        else:
            raise ParametrosInvalidosError(f"Tipo no soportado para '{nombre}'.")
        if "enum" in esquema and valor not in esquema["enum"]:
            raise ParametrosInvalidosError(f"'{nombre}' tiene un valor no permitido.")

    def ejecutar(self, entrada: Any) -> str:
        argumentos = self._validar(entrada)
        resultado = self.funcion(**argumentos)
        if isinstance(resultado, BaseModel):
            texto = resultado.model_dump_json()
        elif isinstance(resultado, str):
            texto = resultado
        else:
            texto = json.dumps(resultado, ensure_ascii=False, default=str)
        if len(texto) > MAX_RESULTADO_CARACTERES:
            raise ErrorHerramienta("El resultado excede el tamaño permitido.")
        return texto


def _referencias_a_stores(funcion: Any) -> bool:
    """Detección superficial de referencias directas a un store."""
    pendientes = [funcion]
    vistos = 0
    while pendientes and vistos < 50:
        actual = pendientes.pop()
        vistos += 1
        if isinstance(actual, _STORES):
            return True
        if isinstance(actual, partial):
            pendientes.extend([actual.func, *actual.args, *actual.keywords.values()])
            continue
        propietario = getattr(actual, "__self__", None)
        if propietario is not None and isinstance(propietario, _STORES):
            return True
        for celda in getattr(actual, "__closure__", None) or ():
            try:
                pendientes.append(celda.cell_contents)
            except ValueError:  # celda vacía
                pass
        pendientes.extend(getattr(actual, "__defaults__", None) or ())
        pendientes.extend((getattr(actual, "__kwdefaults__", None) or {}).values())
    return False


class RegistroHerramientas:
    """Catálogo de herramientas de solo lectura disponibles para el agente."""

    def __init__(self, herramientas: Sequence[Herramienta] = ()) -> None:
        self._por_nombre: dict[str, Herramienta] = {}
        for herramienta in herramientas:
            self.registrar(herramienta)

    def registrar(self, herramienta: Herramienta) -> None:
        if not isinstance(herramienta, Herramienta):
            raise HerramientaInvalidaError("Solo se registran objetos Herramienta.")
        nombre = herramienta.nombre
        if herramienta.capacidad is not Capacidad.LECTURA:
            raise HerramientaNoPermitidaError(
                f"'{nombre}' no es de solo lectura."
            )
        if any(fragmento in nombre for fragmento in FRAGMENTOS_PROHIBIDOS):
            raise HerramientaNoPermitidaError(
                f"'{nombre}' parece una operación de escritura o administrativa."
            )
        if nombre not in NOMBRES_PERMITIDOS:
            raise HerramientaNoPermitidaError(
                f"'{nombre}' no está en la lista blanca de herramientas."
            )
        if _referencias_a_stores(herramienta.funcion):
            raise HerramientaNoPermitidaError(
                f"'{nombre}' referencia directamente un store."
            )
        if nombre in self._por_nombre:
            raise HerramientaInvalidaError(f"'{nombre}' ya está registrada.")
        self._por_nombre[nombre] = herramienta

    def __contains__(self, nombre: object) -> bool:
        return isinstance(nombre, str) and nombre in self._por_nombre

    def nombres(self) -> list[str]:
        return list(self._por_nombre)

    def a_api(self) -> list[dict]:
        return [h.a_api() for h in self._por_nombre.values()]

    def ejecutar(self, nombre: Any, entrada: Any) -> tuple[str, bool]:
        """Ejecuta una herramienta. Devuelve (texto, es_error). Nunca lanza."""
        resultado = self.ejecutar_detallado(nombre, entrada)
        return resultado.texto, resultado.es_error

    def ejecutar_detallado(self, nombre: Any, entrada: Any) -> "ResultadoHerramienta":
        """Como ``ejecutar``, con el código de error y los NOMBRES de los
        argumentos rechazados (para la traza del servidor). Nunca lanza."""
        if not isinstance(nombre, str) or nombre not in self._por_nombre:
            disponibles = ", ".join(self._por_nombre)
            return ResultadoHerramienta(
                f"La herramienta solicitada no existe. Disponibles: {disponibles}.",
                True,
                ERROR_HERRAMIENTA_DESCONOCIDA,
            )
        try:
            return ResultadoHerramienta(self._por_nombre[nombre].ejecutar(entrada), False)
        except ParametrosInvalidosError as error:
            return ResultadoHerramienta(
                str(error),
                True,
                error.codigo,
                nombres_seguros(error.argumentos),
                contar_descartados(error.argumentos),
            )
        except ErrorHerramienta as error:
            return ResultadoHerramienta(str(error), True, ERROR_EJECUCION)
        except Exception as error:  # nunca se filtra el detalle al modelo
            logger.error(
                "Fallo inesperado en la herramienta %s (%s)",
                nombre,
                type(error).__name__,
            )
            return ResultadoHerramienta(
                "Error interno al ejecutar la herramienta.", True, ERROR_EJECUCION
            )


@dataclass(frozen=True)
class ResultadoHerramienta:
    texto: str
    es_error: bool
    codigo_error: Optional[str] = None
    argumentos_rechazados: tuple = ()
    # Claves rechazadas que NO son identificadores simples (vacías, con
    # tildes, guiones, símbolos...): solo se cuentan, nunca se registran.
    argumentos_descartados: int = 0
