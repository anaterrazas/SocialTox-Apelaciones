"""Almacén de análisis del agente de apelaciones (Etapa 2B).

Gestiona SOLO el ciclo de vida de los análisis (EN_CURSO, COMPLETADO,
FALLIDO), la deduplicación, los reanálisis y los límites de uso. Es
independiente de ApelacionesStore, IncidentesStore y ModerationStore: no los
importa, no los consulta y no los modifica. Que la apelación siga PENDIENTE
corresponde a la capa de servicio (Etapa 2D).

Estados del análisis (distintos de los de la apelación):
    EN_CURSO    hay una ejecución en marcha.
    COMPLETADO  terminó y hay un resultado estructurado válido.
    FALLIDO     terminó por un error técnico (o venció) sin resultado.
``INSUFICIENTE`` NO es un estado: es una recomendación que el agente puede
devolver dentro del resultado de un análisis COMPLETADO.

Política (documentada y comprobada en tests/test_analisis_store.py)
-------------------------------------------------------------------
Deduplicación
  * Solo puede haber un análisis EN_CURSO por apelación; un segundo
    ``reclamar`` falla con AnalisisEnCursoError (atómico bajo el lock).
  * Si existe un resultado COMPLETADO, ``reclamar`` lo devuelve como caché
    (no consume cupo) salvo que se pida ``reanalizar=True`` de forma explícita.
  * Si el último intento FALLÓ y nunca hubo resultado, ``reclamar`` permite un
    nuevo intento. Si hubo un resultado previo (reanálisis fallido), el
    resultado previo sigue siendo el caché.
Reanálisis
  * Es explícito (``reanalizar=True``), nunca automático, y nunca puede
    solaparse con otra ejecución de la misma apelación.
Límites (todos configurables en el constructor; cada INICIO de ejecución
consume cupo, termine bien, mal o vencido; el caché y los rechazos no)
  * ``max_por_apelacion`` (2): ejecuciones totales de una apelación, contando
    el análisis inicial, los reintentos tras fallo y los reanálisis.
  * ``max_por_hora`` (3) y ``max_por_dia`` (10): inicios globales en ventanas
    DESLIZANTES de 1 h y 24 h. Un inicio deja de contar exactamente cuando
    transcurre la ventana completa (inicio <= ahora - ventana).
  * Se comprueban en este orden: apelación, hora, día.
Vencimiento (perezoso, sin hilos ni temporizadores)
  * Un EN_CURSO que alcanza ``timeout_en_curso_segundos`` (180) pasa a FALLIDO
    con código ``ANALISIS_EXPIRADO`` al consultar, reclamar, completar o
    fallar. Un ``completar`` tardío del intento vencido se rechaza. La traza
    del intento vencido se conserva en ``historial``.

Seguridad: no se guardan comentarios, motivos, claves, tokens ni mensajes de
excepción; solo estado, resultado estructurado validado y metadatos mínimos.
Los resultados se guardan como estructuras inmutables y nunca se exponen
objetos mutables internos. Los identificadores son internos del servidor y no
deben llegar a las herramientas del LLM. No importa red ni Anthropic.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from threading import RLock
from types import MappingProxyType
from typing import Any, Callable, Mapping, Optional
from uuid import uuid4

EN_CURSO = "EN_CURSO"
COMPLETADO = "COMPLETADO"
FALLIDO = "FALLIDO"
ESTADOS = (EN_CURSO, COMPLETADO, FALLIDO)

CODIGO_EXPIRADO = "ANALISIS_EXPIRADO"
CODIGO_ERROR_POR_DEFECTO = "ERROR_INTERNO"

LIMITE_POR_APELACION = "POR_APELACION"
LIMITE_POR_HORA = "POR_HORA"
LIMITE_POR_DIA = "POR_DIA"

MAX_POR_HORA_DEFECTO = 3
MAX_POR_DIA_DEFECTO = 10
MAX_POR_APELACION_DEFECTO = 2
TIMEOUT_EN_CURSO_DEFECTO = 180.0

_VENTANA_HORA = timedelta(hours=1)
_VENTANA_DIA = timedelta(hours=24)

_MAX_CONFIGURABLE = 1000
_MAX_LONGITUD_ID = 100
_PATRON_CODIGO = re.compile(r"^[A-Z][A-Z0-9_]{2,39}$")

# Límites del resultado estructurado.
_MAX_PROFUNDIDAD = 6
_MAX_NODOS = 500
_MAX_ELEMENTOS = 50
_MAX_LONGITUD_TEXTO = 2000
_MAX_LONGITUD_CLAVE = 64
_CLAVES_EXACTAS_PROHIBIDAS = frozenset(
    {"token", "comentario", "comentario_original", "motivo",
     "motivo_apelacion", "id_sesion"}
)
_FRAGMENTOS_CLAVE_PROHIBIDOS = (
    "api_key", "apikey", "authorization", "bearer", "secret", "password",
    "cookie", "razonamiento", "reasoning", "thinking", "chain_of_thought",
    "session",
)
_FRAGMENTOS_VALOR_PROHIBIDOS = ("sk-ant-", "bearer ")


# ----------------------------------------------------------------------
# Errores (mensajes genéricos: nunca incluyen datos aportados por el cliente)
# ----------------------------------------------------------------------
class AnalisisError(Exception):
    pass


class IdentificadorInvalidoError(AnalisisError):
    pass


class AnalisisNoEncontradoError(AnalisisError):
    pass


class AnalisisNoEnCursoError(AnalisisError):
    """El análisis existe pero ya no está EN_CURSO (terminó o venció)."""


class AnalisisEnCursoError(AnalisisError):
    """Ya hay un análisis EN_CURSO para esa apelación."""


class ResultadoInvalidoError(AnalisisError):
    pass


class CodigoErrorInvalidoError(AnalisisError):
    pass


class LimiteAnalisisError(AnalisisError):
    """Se superó un límite de uso. ``limite`` indica cuál."""

    def __init__(self, limite: str, reintentar_despues_segundos: Optional[int] = None):
        super().__init__(f"Límite de análisis alcanzado ({limite}).")
        self.limite = limite
        self.reintentar_despues_segundos = reintentar_despues_segundos


# ----------------------------------------------------------------------
# Estructuras inmutables
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class Analisis:
    """Intento de análisis. Inmutable; ``resultado`` es de solo lectura."""

    id: str
    apelacion_id: str
    estado: str
    intento: int
    es_reanalisis: bool
    fecha_inicio: datetime
    fecha_fin: Optional[datetime] = None
    duracion_segundos: Optional[float] = None
    codigo_error: Optional[str] = None
    resultado: Optional[Mapping[str, Any]] = None


@dataclass(frozen=True)
class Reclamo:
    """Resultado de ``reclamar``: o se inició una ejecución o se sirve caché."""

    iniciado: bool
    desde_cache: bool
    analisis: Analisis


def descongelar(valor: Any) -> Any:
    """Copia mutable (dict/list) de una estructura inmutable del almacén."""
    if isinstance(valor, Mapping):
        return {k: descongelar(v) for k, v in valor.items()}
    if isinstance(valor, (tuple, list)):
        return [descongelar(v) for v in valor]
    return valor


# ----------------------------------------------------------------------
# Validación
# ----------------------------------------------------------------------
def _entero_configurable(nombre: str, valor: Any) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise ValueError(f"{nombre} debe ser un entero.")
    if not 1 <= valor <= _MAX_CONFIGURABLE:
        raise ValueError(f"{nombre} debe estar entre 1 y {_MAX_CONFIGURABLE}.")
    return valor


def _validar_id_apelacion(apelacion_id: Any) -> str:
    if (
        not isinstance(apelacion_id, str)
        or not apelacion_id.strip()
        or len(apelacion_id) > _MAX_LONGITUD_ID
        or any(unicodedata.category(c) in ("Cc", "Cf") for c in apelacion_id)
    ):
        raise IdentificadorInvalidoError("Identificador de apelación inválido.")
    return apelacion_id


def _clave_prohibida(clave: str) -> bool:
    normal = clave.casefold()
    return normal in _CLAVES_EXACTAS_PROHIBIDAS or any(
        f in normal for f in _FRAGMENTOS_CLAVE_PROHIBIDOS
    )


def _congelar(valor: Any, profundidad: int, contador: list) -> Any:
    contador[0] += 1
    if contador[0] > _MAX_NODOS or profundidad > _MAX_PROFUNDIDAD:
        raise ResultadoInvalidoError("El resultado es demasiado grande o profundo.")
    if valor is None or isinstance(valor, bool):
        return valor
    if isinstance(valor, int):
        return valor
    if isinstance(valor, float):
        if not math.isfinite(valor):
            raise ResultadoInvalidoError("El resultado contiene números no finitos.")
        return valor
    if isinstance(valor, str):
        if len(valor) > _MAX_LONGITUD_TEXTO:
            raise ResultadoInvalidoError("El resultado contiene un texto demasiado largo.")
        if any(
            unicodedata.category(c) in ("Cc", "Cf") and c not in "\n\t"
            for c in valor
        ):
            raise ResultadoInvalidoError("El resultado contiene caracteres de control.")
        minusculas = valor.casefold()
        if any(f in minusculas for f in _FRAGMENTOS_VALOR_PROHIBIDOS):
            raise ResultadoInvalidoError("El resultado parece contener un secreto.")
        return valor
    if isinstance(valor, (list, tuple)):
        if len(valor) > _MAX_ELEMENTOS:
            raise ResultadoInvalidoError("El resultado contiene listas demasiado largas.")
        return tuple(_congelar(v, profundidad + 1, contador) for v in valor)
    if isinstance(valor, Mapping):
        if len(valor) > _MAX_ELEMENTOS:
            raise ResultadoInvalidoError("El resultado contiene demasiados campos.")
        copia = {}
        for clave, v in valor.items():
            if (
                not isinstance(clave, str)
                or not clave
                or len(clave) > _MAX_LONGITUD_CLAVE
                or _clave_prohibida(clave)
            ):
                raise ResultadoInvalidoError("El resultado contiene un campo no permitido.")
            copia[clave] = _congelar(v, profundidad + 1, contador)
        return MappingProxyType(copia)
    raise ResultadoInvalidoError("El resultado contiene un tipo no soportado.")


def _validar_resultado(resultado: Any) -> Mapping[str, Any]:
    if not isinstance(resultado, Mapping) or not resultado:
        raise ResultadoInvalidoError("El resultado debe ser un objeto no vacío.")
    return _congelar(resultado, 0, [0])


def _validar_codigo(codigo: Any) -> str:
    if not isinstance(codigo, str) or not _PATRON_CODIGO.match(codigo):
        raise CodigoErrorInvalidoError(
            "El código de error debe ser genérico (MAYUSCULAS_Y_GUION_BAJO)."
        )
    return codigo


def _duracion(inicio: datetime, fin: datetime) -> float:
    return round(max(0.0, (fin - inicio).total_seconds()), 3)


def _reloj_utc() -> datetime:
    return datetime.now(timezone.utc)


class _Entrada:
    """Intentos de una apelación (el último es el vigente). Interno."""

    __slots__ = ("intentos",)

    def __init__(self) -> None:
        self.intentos: list[Analisis] = []


# ----------------------------------------------------------------------
class AnalisisStore:
    """Estado de los análisis del agente por apelación (RAM, con RLock)."""

    def __init__(
        self,
        *,
        max_por_hora: int = MAX_POR_HORA_DEFECTO,
        max_por_dia: int = MAX_POR_DIA_DEFECTO,
        max_por_apelacion: int = MAX_POR_APELACION_DEFECTO,
        timeout_en_curso_segundos: float = TIMEOUT_EN_CURSO_DEFECTO,
        reloj: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._max_por_hora = _entero_configurable("max_por_hora", max_por_hora)
        self._max_por_dia = _entero_configurable("max_por_dia", max_por_dia)
        self._max_por_apelacion = _entero_configurable(
            "max_por_apelacion", max_por_apelacion
        )
        if (
            isinstance(timeout_en_curso_segundos, bool)
            or not isinstance(timeout_en_curso_segundos, (int, float))
            or not math.isfinite(timeout_en_curso_segundos)
            or timeout_en_curso_segundos <= 0
        ):
            raise ValueError("timeout_en_curso_segundos debe ser un número > 0.")
        self._timeout = timedelta(seconds=timeout_en_curso_segundos)
        if reloj is not None and not callable(reloj):
            raise ValueError("reloj debe ser invocable.")
        self._reloj = reloj or _reloj_utc

        # Un único lock protege todo. Nunca se invoca nada externo salvo el
        # reloj (rápido, sin E/S) mientras se mantiene.
        self._lock = RLock()
        self._entradas: dict[str, _Entrada] = {}
        self._por_id: dict[str, str] = {}  # id de análisis -> id de apelación
        self._inicios: deque = deque()  # inicios globales (ventanas de uso)

    # ------------------------------------------------------------------
    # Internos (siempre con el lock tomado)
    # ------------------------------------------------------------------
    def _ahora(self) -> datetime:
        ahora = self._reloj()
        if not isinstance(ahora, datetime) or ahora.tzinfo is None:
            raise ValueError("El reloj debe devolver datetime con zona horaria.")
        return ahora

    def _expirar(self, entrada: _Entrada, ahora: datetime) -> None:
        """Vencimiento perezoso del intento vigente."""
        if not entrada.intentos:
            return
        actual = entrada.intentos[-1]
        if actual.estado != EN_CURSO:
            return
        limite = actual.fecha_inicio + self._timeout
        if ahora >= limite:
            entrada.intentos[-1] = replace(
                actual,
                estado=FALLIDO,
                fecha_fin=limite,
                duracion_segundos=_duracion(actual.fecha_inicio, limite),
                codigo_error=CODIGO_EXPIRADO,
            )

    def _entrada_vigente(self, apelacion_id: str, ahora: datetime) -> Optional[_Entrada]:
        entrada = self._entradas.get(apelacion_id)
        if entrada is not None:
            self._expirar(entrada, ahora)
        return entrada

    @staticmethod
    def _ultimo_completado(entrada: _Entrada) -> Optional[Analisis]:
        for analisis in reversed(entrada.intentos):
            if analisis.estado == COMPLETADO:
                return analisis
        return None

    def _comprobar_limites_globales(self, ahora: datetime) -> None:
        while self._inicios and self._inicios[0] <= ahora - _VENTANA_DIA:
            self._inicios.popleft()
        inicios = sorted(self._inicios)
        for nombre, maximo, ventana in (
            (LIMITE_POR_HORA, self._max_por_hora, _VENTANA_HORA),
            (LIMITE_POR_DIA, self._max_por_dia, _VENTANA_DIA),
        ):
            dentro = [t for t in inicios if t > ahora - ventana]
            if len(dentro) >= maximo:
                # Cuando venza el inicio (len - maximo) quedará cupo.
                libera = dentro[len(dentro) - maximo] + ventana - ahora
                espera = max(1, math.ceil(libera.total_seconds()))
                raise LimiteAnalisisError(nombre, espera)

    # ------------------------------------------------------------------
    # Operaciones de escritura
    # ------------------------------------------------------------------
    def reclamar(self, apelacion_id: str, *, reanalizar: bool = False) -> Reclamo:
        """Reclama la ejecución de un análisis (atómico).

        Devuelve ``Reclamo(iniciado=True)`` con un intento EN_CURSO, o
        ``Reclamo(desde_cache=True)`` con el último resultado COMPLETADO.
        Lanza AnalisisEnCursoError o LimiteAnalisisError si no procede.
        """
        apelacion_id = _validar_id_apelacion(apelacion_id)
        if not isinstance(reanalizar, bool):
            raise ValueError("reanalizar debe ser booleano.")

        with self._lock:
            ahora = self._ahora()
            entrada = self._entrada_vigente(apelacion_id, ahora)

            if entrada is not None and entrada.intentos:
                if entrada.intentos[-1].estado == EN_CURSO:
                    raise AnalisisEnCursoError("Ya hay un análisis en curso.")
                completado = self._ultimo_completado(entrada)
                if completado is not None and not reanalizar:
                    return Reclamo(iniciado=False, desde_cache=True, analisis=completado)
                es_reanalisis = completado is not None
                numero = len(entrada.intentos) + 1
            else:
                es_reanalisis = False
                numero = 1

            if numero > self._max_por_apelacion:
                raise LimiteAnalisisError(LIMITE_POR_APELACION)
            self._comprobar_limites_globales(ahora)

            if entrada is None:
                entrada = self._entradas.setdefault(apelacion_id, _Entrada())
            nuevo = Analisis(
                id=uuid4().hex,
                apelacion_id=apelacion_id,
                estado=EN_CURSO,
                intento=numero,
                es_reanalisis=es_reanalisis,
                fecha_inicio=ahora,
            )
            entrada.intentos.append(nuevo)
            self._por_id[nuevo.id] = apelacion_id
            self._inicios.append(ahora)
            return Reclamo(iniciado=True, desde_cache=False, analisis=nuevo)

    def _transicionar(self, analisis_id: Any, construir) -> Analisis:
        if not isinstance(analisis_id, str) or analisis_id not in self._por_id:
            raise AnalisisNoEncontradoError("El análisis no existe.")
        entrada = self._entradas[self._por_id[analisis_id]]
        ahora = self._ahora()
        self._expirar(entrada, ahora)
        for i, analisis in enumerate(entrada.intentos):
            if analisis.id == analisis_id:
                if analisis.estado != EN_CURSO:
                    raise AnalisisNoEnCursoError("El análisis ya no está en curso.")
                entrada.intentos[i] = construir(analisis, ahora)
                return entrada.intentos[i]
        raise AnalisisNoEncontradoError("El análisis no existe.")  # inalcanzable

    def completar(self, analisis_id: str, resultado: Mapping[str, Any]) -> Analisis:
        """EN_CURSO -> COMPLETADO con un resultado estructurado válido."""
        congelado = _validar_resultado(resultado)  # fuera del lock

        def construir(analisis: Analisis, ahora: datetime) -> Analisis:
            return replace(
                analisis,
                estado=COMPLETADO,
                fecha_fin=ahora,
                duracion_segundos=_duracion(analisis.fecha_inicio, ahora),
                resultado=congelado,
            )

        with self._lock:
            return self._transicionar(analisis_id, construir)

    def fallar(
        self, analisis_id: str, codigo_error: str = CODIGO_ERROR_POR_DEFECTO
    ) -> Analisis:
        """EN_CURSO -> FALLIDO con un código de error genérico."""
        codigo = _validar_codigo(codigo_error)

        def construir(analisis: Analisis, ahora: datetime) -> Analisis:
            return replace(
                analisis,
                estado=FALLIDO,
                fecha_fin=ahora,
                duracion_segundos=_duracion(analisis.fecha_inicio, ahora),
                codigo_error=codigo,
            )

        with self._lock:
            return self._transicionar(analisis_id, construir)

    def descartar(self, analisis_id: str) -> None:
        """Retira un intento EN_CURSO que NUNCA llegó a ejecutarse.

        Es para solicitudes rechazadas localmente antes de contactar al
        proveedor (límite de llamadas o presupuesto): no deja rastro, no
        consume un intento de la apelación ni cupo por hora/día y no queda
        ningún EN_CURSO. No sirve para fallos reales (esos usan ``fallar``).
        Atómico bajo el mismo lock que ``reclamar``.
        """
        with self._lock:
            if not isinstance(analisis_id, str) or analisis_id not in self._por_id:
                raise AnalisisNoEncontradoError("El análisis no existe.")
            apelacion_id = self._por_id[analisis_id]
            entrada = self._entradas[apelacion_id]
            self._expirar(entrada, self._ahora())
            for i, analisis in enumerate(entrada.intentos):
                if analisis.id != analisis_id:
                    continue
                if analisis.estado != EN_CURSO:
                    raise AnalisisNoEnCursoError("El análisis ya no está en curso.")
                del entrada.intentos[i]
                del self._por_id[analisis_id]
                try:
                    self._inicios.remove(analisis.fecha_inicio)
                except ValueError:  # ya salió de la ventana de 24 h
                    pass
                if not entrada.intentos:
                    del self._entradas[apelacion_id]
                return
            raise AnalisisNoEncontradoError("El análisis no existe.")  # inalcanzable

    # ------------------------------------------------------------------
    # Consultas (devuelven estructuras inmutables)
    # ------------------------------------------------------------------
    def obtener(self, apelacion_id: str) -> Optional[Analisis]:
        """Intento vigente (el último) de la apelación, o None."""
        apelacion_id = _validar_id_apelacion(apelacion_id)
        with self._lock:
            entrada = self._entrada_vigente(apelacion_id, self._ahora())
            if entrada is None or not entrada.intentos:
                return None
            return entrada.intentos[-1]

    def consultar_estado(self, apelacion_id: str) -> Optional[str]:
        analisis = self.obtener(apelacion_id)
        return None if analisis is None else analisis.estado

    def obtener_resultado(self, apelacion_id: str) -> Optional[Mapping[str, Any]]:
        """Resultado del último análisis COMPLETADO (solo lectura), o None."""
        apelacion_id = _validar_id_apelacion(apelacion_id)
        with self._lock:
            entrada = self._entrada_vigente(apelacion_id, self._ahora())
            if entrada is None:
                return None
            completado = self._ultimo_completado(entrada)
            return None if completado is None else completado.resultado

    def historial(self, apelacion_id: str) -> tuple:
        """Todos los intentos de la apelación, del más antiguo al más reciente."""
        apelacion_id = _validar_id_apelacion(apelacion_id)
        with self._lock:
            entrada = self._entrada_vigente(apelacion_id, self._ahora())
            return () if entrada is None else tuple(entrada.intentos)

    def uso_actual(self) -> Mapping[str, int]:
        """Inicios dentro de las ventanas de 1 h y 24 h (para diagnóstico)."""
        with self._lock:
            ahora = self._ahora()
            return MappingProxyType(
                {
                    "ultima_hora": sum(1 for t in self._inicios if t > ahora - _VENTANA_HORA),
                    "ultimo_dia": sum(1 for t in self._inicios if t > ahora - _VENTANA_DIA),
                }
            )
