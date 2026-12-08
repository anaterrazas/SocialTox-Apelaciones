"""Cliente REAL de Anthropic (Etapa 2E). Implementado, pero DESACTIVADO por
defecto: nadie lo construye salvo ``api.proveedor_llm`` y solo con la
configuración explícita completa. Ninguna prueba automatizada lo conecta a
Internet (se inyecta un SDK simulado).

Qué hace
  * Adapta ``messages.create`` del SDK oficial a la interfaz ``ClienteLLM``
    (bloques de texto y de uso de herramientas; descarta cualquier bloque de
    razonamiento, que jamás se guarda ni se muestra).
  * Aplica los topes ANTES de contactar al proveedor: tokens de entrada
    (estimados), tokens de salida, número de solicitudes, número de análisis
    reales, presupuesto estimado y triaje real (deshabilitado por defecto).
  * Nunca reintenta: ``max_retries=0`` en el SDK y un solo intento por
    solicitud. Un fallo se convierte en ``ErrorProveedor`` con un código fijo
    (sin texto del proveedor, sin claves, sin contenido de la solicitud).
  * Registra tokens reales devueltos por la API, duración, errores y costo
    ESTIMADO. El costo real facturado solo consta en la consola de Anthropic.

Límites que viven en RAM: el contador de análisis, de solicitudes y el costo
acumulado se reinician al reiniciar el proceso. No son un presupuesto
persistente ni un tope financiero de la cuenta de Anthropic.

Fuentes verificadas (documentación oficial, consultadas el 2026-12-06):
  https://platform.claude.com/docs/en/models/haiku-5-5/overview
  https://platform.claude.com/docs/en/about-claude/pricing
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from threading import Lock
from typing import Any, Callable, Mapping, Optional

from api.agente.cliente_llm import (
    ENTRADA_EXCEDE_LIMITE,
    LIMITE_LLAMADAS_REALES,
    PRECIOS_NO_VERIFICADOS,
    PRESUPUESTO_AGOTADO,
    PROVEEDOR_AUTENTICACION,
    PROVEEDOR_CONEXION,
    PROVEEDOR_ERROR,
    PROVEEDOR_LIMITE,
    PROVEEDOR_NO_CONFIGURADO,
    PROVEEDOR_RESPUESTA_INVALIDA,
    PROVEEDOR_TIMEOUT,
    TRIAJE_REAL_DESHABILITADO,
    BloqueTexto,
    BloqueUsoHerramienta,
    ClienteLLM,
    ErrorProveedor,
    RespuestaLLM,
)

logger = logging.getLogger(__name__)

_MILLON = Decimal(1_000_000)

# Estimación de tokens de ENTRADA sin contactar a nadie. Se usa la cantidad de
# BYTES UTF-8 de la solicitud serializada: un token cubre al menos un byte, así
# que los bytes son una cota superior razonable del número de tokens para
# español, emojis y caracteres especiales (un emoji de 4 bytes suele ser 1-3
# tokens; contar 4 sobrestima). A eso se suman una sobrecarga fija (marcos del
# mensaje y definición de herramientas: la documentación indica ~300-400
# tokens) y un margen porcentual. SIGUE SIENDO UNA ESTIMACIÓN LOCAL: no es un
# conteo del proveedor ni garantiza un tope financiero.
SOBRECARGA_FIJA_TOKENS = 1024
MARGEN_ESTIMACION = Decimal("1.10")
ESFUERZOS_COMPATIBLES = ("low", "medium", "high")  # con thinking desactivado


def estimar_tokens_entrada(sistema: str, mensajes: list, herramientas: list) -> int:
    """Cota conservadora (por exceso) de los tokens de entrada. Sin red."""
    serializado = sistema + json.dumps([mensajes, herramientas], ensure_ascii=False)
    en_bytes = len(serializado.encode("utf-8"))
    return int((Decimal(en_bytes + SOBRECARGA_FIJA_TOKENS) * MARGEN_ESTIMACION).to_integral_value(rounding="ROUND_CEILING"))


# ----------------------------------------------------------------------
# Precios verificados (solo estos se usan para estimar costos)
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class PreciosVerificados:
    modelo: str
    entrada_usd_por_mtok: Decimal
    salida_usd_por_mtok: Decimal
    umbral_prompt_largo: int
    entrada_larga_usd_por_mtok: Decimal
    salida_larga_usd_por_mtok: Decimal
    fuente: str
    verificado_el: str

    def costo(self, tokens_entrada: int, tokens_salida: int) -> Decimal:
        """Costo en USD. Un prompt de más de ``umbral_prompt_largo`` tokens de
        entrada paga las tarifas largas (según la página oficial de precios)."""
        largo = tokens_entrada > self.umbral_prompt_largo
        pe = self.entrada_larga_usd_por_mtok if largo else self.entrada_usd_por_mtok
        ps = self.salida_larga_usd_por_mtok if largo else self.salida_usd_por_mtok
        return (Decimal(tokens_entrada) * pe + Decimal(tokens_salida) * ps) / _MILLON


# Claude Haiku 5.5: precios oficiales por millón de tokens (sin caché, sin
# lote, sin multiplicador de residencia de datos).
PRECIOS_VERIFICADOS: Mapping[str, PreciosVerificados] = {
    "claude-haiku-5-5": PreciosVerificados(
        modelo="claude-haiku-5-5",
        entrada_usd_por_mtok=Decimal("0.10"),
        salida_usd_por_mtok=Decimal("0.50"),
        umbral_prompt_largo=100_000,
        entrada_larga_usd_por_mtok=Decimal("0.50"),
        salida_larga_usd_por_mtok=Decimal("2.50"),
        fuente="https://platform.claude.com/docs/en/about-claude/pricing",
        verificado_el="2026-12-06",
    )
}


def estimar_costo(
    modelo: str, tokens_entrada: Optional[int], tokens_salida: Optional[int]
) -> Optional[Decimal]:
    """Costo estimado en USD o None si no hay precios verificados o faltan
    datos. Nunca inventa un valor."""
    precios = PRECIOS_VERIFICADOS.get(modelo)
    if precios is None or tokens_entrada is None or tokens_salida is None:
        return None
    return precios.costo(tokens_entrada, tokens_salida)


# ----------------------------------------------------------------------
# Control atómico de llamadas reales y presupuesto
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class _Reserva:
    peor_caso: Decimal


class ControlProveedor:
    """Cuenta y limita las llamadas reales. Un único Lock hace atómicas las
    comprobaciones y los registros, también ante solicitudes concurrentes."""

    def __init__(
        self,
        *,
        max_analisis: int = 1,
        max_solicitudes: int = 10,
        presupuesto_usd: Decimal = Decimal("5"),
        triaje_habilitado: bool = False,
    ) -> None:
        for nombre, valor in (("max_analisis", max_analisis), ("max_solicitudes", max_solicitudes)):
            if isinstance(valor, bool) or not isinstance(valor, int) or valor < 1:
                raise ValueError(f"{nombre} debe ser un entero positivo.")
        if not isinstance(presupuesto_usd, Decimal) or not presupuesto_usd.is_finite() or presupuesto_usd <= 0:
            raise ValueError("presupuesto_usd debe ser un Decimal positivo.")
        self._max_analisis = max_analisis
        self._max_solicitudes = max_solicitudes
        self._presupuesto = presupuesto_usd
        self._triaje = bool(triaje_habilitado)
        self._lock = Lock()
        self._analisis = 0
        self._solicitudes = 0
        self._tokens_entrada = 0
        self._tokens_salida = 0
        self._con_uso = 0
        self._sin_uso = 0
        self._subestimaciones = 0
        self._costo = Decimal(0)  # liquidado (estimado)
        self._reservado = Decimal(0)  # peor caso de solicitudes en vuelo
        self._errores: dict = {}
        self._duracion = 0.0

    # -- autorización -----------------------------------------------------
    def autorizar(
        self,
        *,
        es_triaje: bool,
        nuevo_analisis: bool,
        precios: Optional[PreciosVerificados],
        tokens_entrada_reserva: int,
        max_tokens_salida: int,
    ) -> _Reserva:
        """Comprueba TODO y, solo si todo pasa, registra la solicitud.

        La reserva es el PEOR CASO permitido: ``tokens_entrada_reserva`` es el
        máximo de entrada configurado (no el tamaño estimado de esta
        solicitud) y ``max_tokens_salida`` el máximo de salida efectivo.
        Así, aunque la estimación local subestimara una solicitud, la reserva
        sigue cubriendo hasta el tope configurado.

        Lanza ``ErrorProveedor`` sin haber contactado al proveedor.
        """
        with self._lock:
            if es_triaje and not self._triaje:
                raise ErrorProveedor(TRIAJE_REAL_DESHABILITADO)
            if precios is None:  # sin precios no se puede garantizar el tope
                raise ErrorProveedor(PRECIOS_NO_VERIFICADOS)
            if nuevo_analisis and self._analisis >= self._max_analisis:
                raise ErrorProveedor(LIMITE_LLAMADAS_REALES)
            if self._solicitudes >= self._max_solicitudes:
                raise ErrorProveedor(LIMITE_LLAMADAS_REALES)
            peor = precios.costo(tokens_entrada_reserva, max_tokens_salida)
            if self._costo + self._reservado + peor > self._presupuesto:
                raise ErrorProveedor(PRESUPUESTO_AGOTADO)
            self._solicitudes += 1
            if nuevo_analisis:
                self._analisis += 1
            self._reservado += peor
            return _Reserva(peor)

    # -- cierre de la solicitud ---------------------------------------------
    def liquidar(
        self,
        reserva: _Reserva,
        *,
        tokens_entrada: Optional[int],
        tokens_salida: Optional[int],
        duracion: float,
        precios: PreciosVerificados,
        costo_no_estimable: bool = False,
        subestimado: bool = False,
    ) -> Optional[Decimal]:
        """Registra el uso real devuelto por la API. Devuelve el costo estimado
        (None si no es estimable; en ese caso se acumula el peor caso)."""
        with self._lock:
            self._reservado -= reserva.peor_caso
            self._duracion += duracion
            if subestimado:
                self._subestimaciones += 1
            if tokens_entrada is None or tokens_salida is None or costo_no_estimable:
                self._sin_uso += 1
                self._costo += reserva.peor_caso  # conservador, marcado como sin uso
                return None
            self._con_uso += 1
            self._tokens_entrada += tokens_entrada
            self._tokens_salida += tokens_salida
            costo = precios.costo(tokens_entrada, tokens_salida)
            self._costo += costo
            return costo

    def registrar_error(
        self, reserva: _Reserva, codigo: str, duracion: float, *, pudo_facturarse: bool
    ) -> None:
        with self._lock:
            self._reservado -= reserva.peor_caso
            if pudo_facturarse:  # p. ej. timeout: no se sabe si se procesó
                self._costo += reserva.peor_caso
            self._duracion += duracion
            self._errores[codigo] = self._errores.get(codigo, 0) + 1

    def registrar_rechazo(self, codigo: str) -> None:
        with self._lock:
            self._errores[codigo] = self._errores.get(codigo, 0) + 1

    # -- observabilidad -----------------------------------------------------
    def instantanea(self) -> dict:
        with self._lock:
            return {
                "solicitudes_autorizadas": self._solicitudes,
                "analisis_reales": self._analisis,
                "tokens_entrada": self._tokens_entrada,
                "tokens_salida": self._tokens_salida,
                "solicitudes_con_uso_reportado": self._con_uso,
                "solicitudes_sin_uso_reportado": self._sin_uso,
                "subestimaciones_de_entrada": self._subestimaciones,
                "costo_estimado_usd": str(self._costo),
                "costo_en_vuelo_peor_caso_usd": str(self._reservado),
                "presupuesto_usd": str(self._presupuesto),
                "errores_por_codigo": dict(self._errores),
                "duracion_total_segundos": round(self._duracion, 3),
                "limites": {
                    "max_analisis_reales": self._max_analisis,
                    "max_solicitudes": self._max_solicitudes,
                    "triaje_real_habilitado": self._triaje,
                },
                "nota": (
                    "Contadores en RAM: se reinician con el proceso. El costo es una "
                    "estimación local; el costo facturado real consta solo en la "
                    "consola de Anthropic."
                ),
            }


# ----------------------------------------------------------------------
# Cliente
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class ParametrosCliente:
    modelo: str
    max_tokens_salida: int
    max_tokens_entrada: int
    timeout_segundos: float
    # Con thinking desactivado, Haiku 5.5 admite esfuerzo high o inferior;
    # xhigh/max provocarían un HTTP 400, por eso no se aceptan.
    esfuerzo: str = "medium"

    def __post_init__(self) -> None:
        if self.esfuerzo not in ESFUERZOS_COMPATIBLES:
            raise ValueError("esfuerzo debe ser low, medium o high.")


def _entero_o_none(valor: Any) -> Optional[int]:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        return None
    return valor


def _clasificar_error(error: BaseException) -> tuple:
    """-> (código seguro, ¿pudo facturarse?). No usa el texto del error."""
    import anthropic  # perezoso: solo existe cuando se intenta una llamada

    if isinstance(error, anthropic.APITimeoutError):
        return PROVEEDOR_TIMEOUT, True
    if isinstance(error, anthropic.APIConnectionError):
        return PROVEEDOR_CONEXION, False
    if isinstance(error, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return PROVEEDOR_AUTENTICACION, False
    if isinstance(error, anthropic.RateLimitError):
        return PROVEEDOR_LIMITE, False
    if isinstance(error, anthropic.APIResponseValidationError):
        return PROVEEDOR_RESPUESTA_INVALIDA, True
    if isinstance(error, anthropic.APIStatusError):
        estado = getattr(error, "status_code", None)
        if estado in (401, 403):
            return PROVEEDOR_AUTENTICACION, False
        if estado == 429:
            return PROVEEDOR_LIMITE, False
        return PROVEEDOR_ERROR, True
    return PROVEEDOR_ERROR, True


class ClienteAnthropic(ClienteLLM):
    """Adaptador del SDK oficial. El SDK se inyecta (``sdk``): las pruebas
    pasan un doble sin red; ``api.proveedor_llm`` pasa el real."""

    proveedor = "anthropic"

    def __init__(
        self,
        *,
        sdk: Any,
        parametros: ParametrosCliente,
        control: ControlProveedor,
        precios: Optional[Mapping[str, PreciosVerificados]] = None,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        if not hasattr(getattr(sdk, "messages", None), "create"):
            raise TypeError("sdk debe exponer messages.create.")
        if not isinstance(parametros, ParametrosCliente):
            raise TypeError("parametros inválidos.")
        if not isinstance(control, ControlProveedor):
            raise TypeError("control debe ser un ControlProveedor.")
        self._sdk = sdk
        self._p = parametros
        self._control = control
        self._precios = PRECIOS_VERIFICADOS if precios is None else precios
        self._reloj = reloj

    @property
    def control(self) -> ControlProveedor:
        return self._control

    @property
    def modelo(self) -> str:
        return self._p.modelo

    def para_solicitud(self) -> ClienteLLM:
        return _VistaSolicitud(self)

    def crear_mensaje(self, *, sistema, mensajes, herramientas, max_tokens) -> RespuestaLLM:
        """Llamada suelta (cada una cuenta como un análisis si trae herramientas)."""
        return self._enviar(sistema, mensajes, herramientas, max_tokens, nuevo_analisis=bool(herramientas))

    # ------------------------------------------------------------------
    def _enviar(self, sistema, mensajes, herramientas, max_tokens, *, nuevo_analisis: bool):
        if (
            not isinstance(sistema, str)
            or not isinstance(mensajes, list)
            or not isinstance(herramientas, list)
            or isinstance(max_tokens, bool)
            or not isinstance(max_tokens, int)
            or max_tokens < 1
        ):
            raise ErrorProveedor(PROVEEDOR_NO_CONFIGURADO)
        max_salida = min(max_tokens, self._p.max_tokens_salida)
        try:
            estimados = estimar_tokens_entrada(sistema, mensajes, herramientas)
        except (TypeError, ValueError):
            raise ErrorProveedor(PROVEEDOR_RESPUESTA_INVALIDA) from None
        if estimados > self._p.max_tokens_entrada:
            self._control.registrar_rechazo(ENTRADA_EXCEDE_LIMITE)
            raise ErrorProveedor(ENTRADA_EXCEDE_LIMITE)

        precios = self._precios.get(self._p.modelo)
        try:
            reserva = self._control.autorizar(
                es_triaje=not herramientas,
                nuevo_analisis=nuevo_analisis,
                precios=precios,
                tokens_entrada_reserva=self._p.max_tokens_entrada,
                max_tokens_salida=max_salida,
            )
        except ErrorProveedor as error:
            self._control.registrar_rechazo(error.codigo)
            logger.warning("Llamada real rechazada antes de contactar al proveedor (%s)", error.codigo)
            raise

        argumentos = {
            "model": self._p.modelo,
            "max_tokens": max_salida,
            "system": sistema,
            "messages": mensajes,
            # Razonamiento desactivado (no se pide ni se guarda; sin él no hay
            # bloques que reenviar entre herramientas) con esfuerzo explícito
            # y compatible: Haiku 5.5 acepta disabled con high o inferior.
            "thinking": {"type": "disabled"},
            "output_config": {"effort": self._p.esfuerzo},
            "timeout": self._p.timeout_segundos,
        }
        if herramientas:
            argumentos["tools"] = herramientas

        inicio = self._reloj()
        try:
            respuesta = self._sdk.messages.create(**argumentos)
        except Exception as error:
            duracion = self._reloj() - inicio
            codigo, facturable = _clasificar_error(error)
            self._control.registrar_error(reserva, codigo, duracion, pudo_facturarse=facturable)
            logger.error(
                "Fallo del proveedor LLM (%s, %s, %.2fs)", codigo, type(error).__name__, duracion
            )
            raise ErrorProveedor(codigo) from None
        duracion = self._reloj() - inicio

        uso = getattr(respuesta, "usage", None)
        entrada = _entero_o_none(getattr(uso, "input_tokens", None))
        salida = _entero_o_none(getattr(uso, "output_tokens", None))
        con_cache = any(
            (_entero_o_none(getattr(uso, n, None)) or 0) > 0
            for n in ("cache_creation_input_tokens", "cache_read_input_tokens")
        )
        costo = self._control.liquidar(
            reserva,
            tokens_entrada=entrada,
            tokens_salida=salida,
            duracion=duracion,
            precios=precios,
            costo_no_estimable=con_cache,  # no se usa caché: sin precio verificado aplicado
            subestimado=entrada is not None and entrada > estimados,
        )
        if entrada is not None and entrada > estimados:
            logger.warning(
                "La estimación local de tokens de entrada fue menor que la real "
                "(estimado=%d, real=%d).", estimados, entrada,
            )
        logger.info(
            "Proveedor LLM: modelo=%s duracion=%.2fs tokens_entrada=%s tokens_salida=%s "
            "costo_estimado_usd=%s",
            self._p.modelo,
            duracion,
            "n/d" if entrada is None else entrada,
            "n/d" if salida is None else salida,
            "n/d" if costo is None else f"{costo:.6f}",
        )
        try:
            return self._convertir(respuesta)
        except ErrorProveedor as error:
            self._control.registrar_rechazo(error.codigo)
            raise

    @staticmethod
    def _convertir(respuesta: Any) -> RespuestaLLM:
        motivo = getattr(respuesta, "stop_reason", None)
        if motivo not in ("tool_use", "end_turn"):  # max_tokens, refusal, pause_turn...
            raise ErrorProveedor(PROVEEDOR_RESPUESTA_INVALIDA)
        bloques = getattr(respuesta, "content", None)
        if not isinstance(bloques, (list, tuple)):
            raise ErrorProveedor(PROVEEDOR_RESPUESTA_INVALIDA)
        convertidos: list = []
        for bloque in bloques:
            tipo = getattr(bloque, "type", None)
            if tipo == "text":
                texto = getattr(bloque, "text", None)
                if not isinstance(texto, str):
                    raise ErrorProveedor(PROVEEDOR_RESPUESTA_INVALIDA)
                convertidos.append(BloqueTexto(texto))
            elif tipo == "tool_use":
                entrada = getattr(bloque, "input", None)
                identificador = getattr(bloque, "id", None)
                nombre = getattr(bloque, "name", None)
                if (
                    not isinstance(entrada, Mapping)
                    or not isinstance(identificador, str)
                    or not isinstance(nombre, str)
                ):
                    raise ErrorProveedor(PROVEEDOR_RESPUESTA_INVALIDA)
                convertidos.append(BloqueUsoHerramienta(identificador, nombre, dict(entrada)))
            elif tipo in ("thinking", "redacted_thinking"):
                continue  # razonamiento privado: se descarta, nunca se almacena
            else:
                raise ErrorProveedor(PROVEEDOR_RESPUESTA_INVALIDA)
        if not convertidos:
            raise ErrorProveedor(PROVEEDOR_RESPUESTA_INVALIDA)
        return RespuestaLLM(contenido=tuple(convertidos), motivo_parada=motivo)


class _VistaSolicitud(ClienteLLM):
    """Cliente de UNA solicitud HTTP: el análisis se cuenta una sola vez, en
    su primera llamada con herramientas (las siguientes iteraciones ReAct y el
    triaje previo no cuentan como análisis nuevos)."""

    def __init__(self, cliente: ClienteAnthropic) -> None:
        self._cliente = cliente
        self._analisis_contado = False
        self._lock = Lock()

    def crear_mensaje(self, *, sistema, mensajes, herramientas, max_tokens) -> RespuestaLLM:
        with self._lock:
            nuevo = bool(herramientas) and not self._analisis_contado
        respuesta = self._cliente._enviar(
            sistema, mensajes, herramientas, max_tokens, nuevo_analisis=nuevo
        )
        if nuevo:
            with self._lock:
                self._analisis_contado = True
        return respuesta
