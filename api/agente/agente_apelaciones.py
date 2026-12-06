"""Agente ReAct de apelaciones (Etapas 2C y ajustes de cierre).

Un único agente que integra tres patrones:
  * Tool Use: el modelo solo puede invocar las herramientas registradas por
    la Etapa 2A (lista blanca, solo lectura, sin argumentos).
  * ReAct: ciclo acotado «el modelo pide herramientas -> observaciones ->
    nueva decisión», hasta una recomendación final validada.
  * Human-in-the-Loop: el agente SOLO recomienda. No aprueba ni rechaza
    apelaciones, no levanta restricciones, no modifica contadores ni
    incidentes: ni tiene acceso a esos stores (solo ve la instantánea de la
    fuente de la Etapa 2A) ni existe ninguna herramienta para hacerlo.

Dos puntos de entrada:
  * ``atender(solicitud, ...)``: el modelo decide primero el tipo de
    interacción (ANALIZAR / SOLICITAR_INFORMACION / FUERA_DE_ALCANCE). Solo
    ANALIZAR llega al análisis. Las otras dos NO reclaman cupo, NO construyen
    la fuente y NO ejecutan herramientas.
  * ``analizar(apelacion_id, ...)``: el análisis en sí (lo usa ``atender``).

Reparto de responsabilidades con la Etapa 2D (HTTP):
  * 2D: autenticar al moderador, resolver el id de la apelación desde la ruta
    (404 si no existe), comprobar que está PENDIENTE (409), acotar el texto
    de la solicitud y traducir errores a códigos HTTP.
  * Agente: decidir el tipo de interacción, exigir que haya apelación
    seleccionada para analizar, y todo lo que ocurre durante el análisis.
  Las acciones de interacción NO son estados de Apelacion ni de AnalisisStore,
  y SOLICITAR_INFORMACION no es INSUFICIENTE (esta última es una
  recomendación de un análisis COMPLETADO).

Clasificador: ``reevaluar_comentario`` es la herramienta controlada que
invoca el servicio de predicción inyectado (en producción,
``analizar_comentario``; el cableado es de la 2D). Es OBLIGATORIO consultarla
antes de recomendar APROBAR o RECHAZAR, y su resultado debe citarse como
evidencia. Si el clasificador falla, el análisis termina FALLIDO
(CLASIFICADOR_NO_DISPONIBLE): nunca se continúa como si hubiera funcionado.

Evidencias verificables: cada observación exitosa recibe un identificador
generado por el servidor (obs_N). El modelo cita (observación, campo, valor)
y el servidor comprueba los tres contra lo que la herramienta devolvió; lo
que se guarda lo deriva el servidor (herramienta y valor reales).

Integración con AnalisisStore (Etapa 2B): reclama el análisis antes de
empezar, sirve el caché, completa o falla al terminar y deja pasar los
errores de límite o de concurrencia. NUNCA mantiene un lock durante las
llamadas al cliente o a las herramientas.

Privacidad: al modelo solo llegan prompts fijos, el texto de la solicitud
(como dato no confiable) y observaciones de las herramientas. El id de la
apelación y el del análisis jamás se envían. El texto intermedio del modelo
junto a sus llamadas a herramientas se DESCARTA: no se guarda ni se reenvía.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from pydantic import ValidationError

from api.agente.cliente_llm import (
    BloqueTexto,
    ErrorProveedor,
    BloqueUsoHerramienta,
    ClienteLLM,
    RespuestaLLM,
)
from api.agente.esquemas import (
    MAX_DATO_EVIDENCIA,
    DecisionInteraccion,
    EvidenciaVerificada,
    RecomendacionAgente,
)
from api.agente.fuente_apelacion import FuenteApelacion, crear_registro_apelacion
from api.agente.prompts import (
    MENSAJE_FUERA_DE_ALCANCE,
    MENSAJE_INICIAL,
    MENSAJE_ORIENTACION_ANALIZAR,
    MENSAJE_ORIENTACION_FUERA_DE_ALCANCE,
    MENSAJE_ORIENTACION_SOLICITAR_INFORMACION,
    MENSAJE_SOLICITAR_INFORMACION,
    PROMPT_ORIENTACION,
    PROMPT_SISTEMA,
    PROMPT_TRIAJE,
    construir_mensaje_orientacion,
    construir_mensaje_triaje,
    envolver_observacion,
    formatear_error_herramienta,
)
from api.analisis_store import (
    Analisis,
    AnalisisError,
    AnalisisNoEnCursoError,
    AnalisisStore,
    ResultadoInvalidoError,
)

logger = logging.getLogger(__name__)

CODIGO_ERROR_CLIENTE = "ERROR_CLIENTE_LLM"
CODIGO_RESPUESTA_INVALIDA = "RESPUESTA_INVALIDA"
CODIGO_LIMITE_ITERACIONES = "LIMITE_ITERACIONES"
CODIGO_LIMITE_LLAMADAS = "LIMITE_LLAMADAS_HERRAMIENTAS"
CODIGO_USO_INDEBIDO = "USO_INDEBIDO_HERRAMIENTAS"
CODIGO_SIN_EVIDENCIA = "RECOMENDACION_SIN_EVIDENCIA"
CODIGO_EVIDENCIA_NO_VERIFICABLE = "EVIDENCIA_NO_VERIFICABLE"
CODIGO_CLASIFICADOR = "CLASIFICADOR_NO_DISPONIBLE"
CODIGO_RESULTADO_INVALIDO = "RESULTADO_INVALIDO"
CODIGO_ERROR_INTERNO = "ERROR_INTERNO"


def _codigo_cliente(error: BaseException) -> str:
    """Código seguro de un fallo del cliente (los del proveedor traen el suyo)."""
    if isinstance(error, ErrorProveedor):
        return error.codigo
    return CODIGO_ERROR_CLIENTE

ACCION_ANALIZAR = "ANALIZAR"
ACCION_SOLICITAR_INFORMACION = "SOLICITAR_INFORMACION"
ACCION_FUERA_DE_ALCANCE = "FUERA_DE_ALCANCE"

ESQUEMA_RESULTADO = "recomendacion.v1"
AVISO_RESULTADO = (
    "Las evidencias fueron verificadas contra las observaciones del servidor; "
    "'fundamentos' es una explicación generada por el modelo y no está "
    "verificada. La decisión final es del moderador."
)

HERRAMIENTA_CLASIFICADOR = "reevaluar_comentario"

_MAX_BLOQUES = 20
_MAX_TEXTO_RESPUESTA = 12000
_MAX_ENTRADA_JSON = 1000
_MAX_TEXTO_SOLICITUD = 1000
_PATRON_USO_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_PATRON_NOMBRE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
# Campos de texto escrito por usuarios: citarlos como evidencia es opcional y,
# si la cita es larga o inexacta, se OMITE (no hace fallar el análisis).
CAMPOS_TEXTO_LIBRE = frozenset({"comentario", "motivo", "comentario_resumido"})
LIMITACION_CITAS_OMITIDAS = (
    "Se omitieron {n} cita(s) de texto de usuario por ser demasiado largas o "
    "no coincidir exactamente; no se consideran evidencia."
)
_MINIMAS_PARA_DECIDIR = frozenset(
    {"obtener_apelacion", "obtener_incidente", HERRAMIENTA_CLASIFICADOR}
)


class _Fallo(Exception):
    """Fallo controlado del agente: lleva un código genérico."""

    def __init__(self, codigo: str) -> None:
        super().__init__(codigo)
        self.codigo = codigo


class _RechazoPrevio(_Fallo):
    """La primera llamada al modelo se rechazó localmente (sin contactarlo)."""


class SolicitudRechazadaError(Exception):
    """El análisis se rechazó ANTES de contactar al proveedor (límite de
    llamadas, presupuesto, etc.). No es un análisis ejecutado ni fallido: el
    intento reclamado se descartó y no consume cupo."""

    def __init__(self, codigo: str) -> None:
        super().__init__(f"Solicitud rechazada antes de contactar al proveedor ({codigo}).")
        self.codigo = codigo


class TriajeFallidoError(Exception):
    """El triaje de la solicitud no pudo completarse (no se hizo ningún análisis
    ni se consumió cupo). ``codigo`` es genérico."""

    def __init__(self, codigo: str) -> None:
        super().__init__(f"No se pudo interpretar la solicitud ({codigo}).")
        self.codigo = codigo


@dataclass(frozen=True)
class ConfigAgente:
    """Límites del ciclo ReAct (todos configurables)."""

    max_iteraciones: int = 6  # peticiones al modelo
    max_llamadas_herramientas: int = 10  # ejecuciones/intentos de herramienta
    max_errores_herramienta: int = 2  # usos indebidos tolerados
    max_tokens: int = 1024
    max_tokens_triaje: int = 128

    def __post_init__(self) -> None:
        for nombre, minimo, maximo in (
            ("max_iteraciones", 1, 20),
            ("max_llamadas_herramientas", 1, 40),
            ("max_errores_herramienta", 0, 10),
            ("max_tokens", 256, 8192),
            ("max_tokens_triaje", 64, 1024),
        ):
            valor = getattr(self, nombre)
            if isinstance(valor, bool) or not isinstance(valor, int):
                raise ValueError(f"{nombre} debe ser un entero.")
            if not minimo <= valor <= maximo:
                raise ValueError(f"{nombre} debe estar entre {minimo} y {maximo}.")


@dataclass(frozen=True)
class SolicitudAgente:
    """Solicitud del moderador, ya autenticada y resuelta por el servidor.

    ``apelacion_id`` lo fija el servidor (p. ej. desde la ruta); None o vacío
    significa «no hay apelación seleccionada». ``texto`` es un mensaje libre
    (puede estar vacío: p. ej. un botón «Analizar»).
    """

    texto: str = ""
    apelacion_id: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.texto, str):
            raise TypeError("texto debe ser str.")
        if len(self.texto) > _MAX_TEXTO_SOLICITUD:
            raise ValueError("texto demasiado largo.")
        if self.apelacion_id is not None and not isinstance(self.apelacion_id, str):
            raise TypeError("apelacion_id debe ser str o None.")

    @property
    def hay_apelacion(self) -> bool:
        return self.apelacion_id is not None and bool(self.apelacion_id.strip())


@dataclass(frozen=True)
class ResultadoEjecucion:
    """Salida de ``analizar``. ``analisis`` es la estructura inmutable del almacén."""

    analisis: Analisis
    desde_cache: bool

    @property
    def estado(self) -> str:
        return self.analisis.estado

    @property
    def resultado(self) -> Optional[Mapping[str, Any]]:
        return self.analisis.resultado

    @property
    def codigo_error(self) -> Optional[str]:
        return self.analisis.codigo_error


@dataclass(frozen=True)
class RespuestaAgente:
    """Salida de ``atender``. ``ejecucion`` solo existe con ANALIZAR."""

    accion: str
    mensaje: Optional[str] = None
    ejecucion: Optional[ResultadoEjecucion] = None


class AgenteApelaciones:
    def __init__(
        self,
        *,
        analisis_store: AnalisisStore,
        cliente: ClienteLLM,
        config: Optional[ConfigAgente] = None,
    ) -> None:
        if not isinstance(analisis_store, AnalisisStore):
            raise TypeError("analisis_store debe ser un AnalisisStore.")
        if not isinstance(cliente, ClienteLLM):
            raise TypeError("cliente debe ser un ClienteLLM.")
        if config is not None and not isinstance(config, ConfigAgente):
            raise TypeError("config debe ser un ConfigAgente.")
        self._store = analisis_store
        self._cliente = cliente
        self._config = config or ConfigAgente()

    # ------------------------------------------------------------------
    # Interacción: decidir qué hacer con la solicitud
    # ------------------------------------------------------------------
    def atender(
        self,
        solicitud: SolicitudAgente,
        proveedor_fuente: Callable[[], FuenteApelacion],
        *,
        reanalizar: bool = False,
        autorizar_triaje: Optional[Callable[[], None]] = None,
    ) -> RespuestaAgente:
        """Decide ANALIZAR / SOLICITAR_INFORMACION / FUERA_DE_ALCANCE.

        Solo ANALIZAR reclama cupo y ejecuta el análisis. Lanza
        TriajeFallidoError si el modelo no responde de forma válida; los
        errores de límite o concurrencia del almacén se propagan.

        ``autorizar_triaje`` se invoca justo antes de cada llamada de triaje
        al modelo (y solo entonces); si lanza, la llamada no se hace. Sirve
        para aplicar el límite de frecuencia del servidor.
        """
        if not isinstance(solicitud, SolicitudAgente):
            raise TypeError("solicitud debe ser un SolicitudAgente.")
        if not callable(proveedor_fuente):
            raise TypeError("proveedor_fuente debe ser invocable.")

        texto = solicitud.texto.strip()
        triaje_con_modelo = False
        if not texto:
            # Sin texto: es un «analizar» directo si hay apelación; si no,
            # falta el dato obligatorio. Sin llamar al modelo.
            accion = (
                ACCION_ANALIZAR if solicitud.hay_apelacion else ACCION_SOLICITAR_INFORMACION
            )
        else:
            if autorizar_triaje is not None:
                autorizar_triaje()
            triaje_con_modelo = True
            accion = self._triar(texto, solicitud.hay_apelacion)

        if accion == ACCION_SOLICITAR_INFORMACION:
            return RespuestaAgente(accion=accion, mensaje=MENSAJE_SOLICITAR_INFORMACION)
        if accion == ACCION_FUERA_DE_ALCANCE:
            return RespuestaAgente(accion=accion, mensaje=MENSAJE_FUERA_DE_ALCANCE)
        ejecucion = self.analizar(
            solicitud.apelacion_id,
            proveedor_fuente,
            reanalizar=reanalizar,
            triaje_con_modelo=triaje_con_modelo,
        )
        return RespuestaAgente(accion=ACCION_ANALIZAR, ejecucion=ejecucion)

    def orientar(
        self,
        texto: str,
        *,
        autorizar_triaje: Optional[Callable[[], None]] = None,
    ) -> RespuestaAgente:
        """Orienta a un USUARIO: solo triaje, nunca analiza ni toca almacenes.

        Sin texto: SOLICITAR_INFORMACION sin llamar al modelo. ANALIZAR no
        evalúa nada: devuelve la explicación de cómo seguir el flujo normal.
        """
        if not isinstance(texto, str):
            raise TypeError("texto debe ser str.")
        texto = texto.strip()
        if not texto:
            return RespuestaAgente(
                accion=ACCION_SOLICITAR_INFORMACION,
                mensaje=MENSAJE_ORIENTACION_SOLICITAR_INFORMACION,
            )
        if autorizar_triaje is not None:
            autorizar_triaje()
        accion = self._llamar_triaje(PROMPT_ORIENTACION, construir_mensaje_orientacion(texto))
        mensajes = {
            ACCION_ANALIZAR: MENSAJE_ORIENTACION_ANALIZAR,
            ACCION_SOLICITAR_INFORMACION: MENSAJE_ORIENTACION_SOLICITAR_INFORMACION,
            ACCION_FUERA_DE_ALCANCE: MENSAJE_ORIENTACION_FUERA_DE_ALCANCE,
        }
        return RespuestaAgente(accion=accion, mensaje=mensajes[accion])

    def _triar(self, texto: str, hay_apelacion: bool) -> str:
        accion = self._llamar_triaje(PROMPT_TRIAJE, construir_mensaje_triaje(texto, hay_apelacion))
        # Invariantes que el modelo no puede saltarse:
        if accion == ACCION_ANALIZAR and not hay_apelacion:
            return ACCION_SOLICITAR_INFORMACION  # no se analiza sin apelación
        if accion == ACCION_SOLICITAR_INFORMACION and hay_apelacion:
            raise TriajeFallidoError(CODIGO_RESPUESTA_INVALIDA)  # nada obligatorio falta
        return accion

    def _llamar_triaje(self, sistema: str, mensaje: str) -> str:
        try:
            respuesta = self._cliente.crear_mensaje(
                sistema=sistema,
                mensajes=[{"role": "user", "content": mensaje}],
                herramientas=[],
                max_tokens=self._config.max_tokens_triaje,
            )
        except Exception as error:
            logger.error("Fallo del cliente LLM en el triaje (%s)", type(error).__name__)
            raise TriajeFallidoError(_codigo_cliente(error)) from None
        try:
            usos, texto_respuesta = self._validar_respuesta(respuesta)
            if usos:  # en el triaje no se ofrecen herramientas
                raise _Fallo(CODIGO_RESPUESTA_INVALIDA)
            return DecisionInteraccion.model_validate_json(texto_respuesta).accion
        except (_Fallo, ValidationError):
            raise TriajeFallidoError(CODIGO_RESPUESTA_INVALIDA) from None

    # ------------------------------------------------------------------
    # Análisis
    # ------------------------------------------------------------------
    def analizar(
        self,
        apelacion_id: str,
        proveedor_fuente: Callable[[], FuenteApelacion],
        *,
        reanalizar: bool = False,
        triaje_con_modelo: bool = False,
    ) -> ResultadoEjecucion:
        """Analiza una apelación ya identificada por el servidor.

        ``proveedor_fuente`` se invoca SOLO si hay que ejecutar (no con
        caché) y debe devolver la fuente de la Etapa 2A de esa apelación.
        Los errores de límite o de análisis en curso del almacén se propagan.
        """
        if not callable(proveedor_fuente):
            raise TypeError("proveedor_fuente debe ser invocable.")

        reclamo = self._store.reclamar(apelacion_id, reanalizar=reanalizar)
        if not reclamo.iniciado:
            return ResultadoEjecucion(analisis=reclamo.analisis, desde_cache=True)

        analisis_id = reclamo.analisis.id
        try:
            resultado = self._ejecutar(proveedor_fuente, triaje_con_modelo)
            completado = self._store.completar(analisis_id, resultado)
            return ResultadoEjecucion(analisis=completado, desde_cache=False)
        except _RechazoPrevio as rechazo:
            # Nada se envió al proveedor: no hay análisis que registrar.
            try:
                self._store.descartar(analisis_id)
            except AnalisisError:
                self._intentar_fallar(analisis_id, rechazo.codigo)
            raise SolicitudRechazadaError(rechazo.codigo) from None
        except _Fallo as fallo:
            return self._cerrar_como_fallido(apelacion_id, analisis_id, fallo.codigo)
        except ResultadoInvalidoError:
            return self._cerrar_como_fallido(
                apelacion_id, analisis_id, CODIGO_RESULTADO_INVALIDO
            )
        except AnalisisNoEnCursoError:
            # El intento venció mientras se ejecutaba: ya consta como FALLIDO.
            return self._cerrar_como_fallido(
                apelacion_id, analisis_id, CODIGO_ERROR_INTERNO
            )
        except Exception as error:  # nunca se guarda ni se registra el mensaje
            logger.error("Fallo inesperado del agente (%s)", type(error).__name__)
            return self._cerrar_como_fallido(
                apelacion_id, analisis_id, CODIGO_ERROR_INTERNO
            )
        except BaseException:
            self._intentar_fallar(analisis_id, CODIGO_ERROR_INTERNO)
            raise

    def _intentar_fallar(self, analisis_id: str, codigo: str) -> None:
        try:
            self._store.fallar(analisis_id, codigo)
        except AnalisisError:
            pass

    def _cerrar_como_fallido(
        self, apelacion_id: str, analisis_id: str, codigo: str
    ) -> ResultadoEjecucion:
        self._intentar_fallar(analisis_id, codigo)
        for intento in self._store.historial(apelacion_id):
            if intento.id == analisis_id:
                return ResultadoEjecucion(analisis=intento, desde_cache=False)
        raise AnalisisError("No se pudo registrar el fallo del análisis.")  # inalcanzable

    # ------------------------------------------------------------------
    def _ejecutar(
        self, proveedor_fuente: Callable[[], FuenteApelacion], triaje_con_modelo: bool = False
    ) -> dict:
        fuente = proveedor_fuente()
        if not isinstance(fuente, FuenteApelacion):
            raise _Fallo(CODIGO_ERROR_INTERNO)
        registro = crear_registro_apelacion(fuente)
        definiciones = registro.a_api()
        cfg = self._config

        mensajes: list = [{"role": "user", "content": MENSAJE_INICIAL}]
        llamadas = 0
        errores = 0
        observaciones: dict = {}  # obs_N -> (herramienta, datos JSON)
        traza: list = []

        for iteracion in range(1, cfg.max_iteraciones + 1):
            try:
                respuesta = self._cliente.crear_mensaje(
                    sistema=PROMPT_SISTEMA,
                    mensajes=copy.deepcopy(mensajes),
                    herramientas=copy.deepcopy(definiciones),
                    max_tokens=cfg.max_tokens,
                )
            except Exception as error:
                logger.error("Fallo del cliente LLM (%s)", type(error).__name__)
                if (
                    iteracion == 1
                    and isinstance(error, ErrorProveedor)
                    and error.rechazo_previo
                ):
                    raise _RechazoPrevio(error.codigo) from None
                raise _Fallo(_codigo_cliente(error)) from None

            usos, texto_final = self._validar_respuesta(respuesta)

            if not usos:
                return self._construir_resultado(
                    texto_final, observaciones, iteracion, llamadas, traza,
                    triaje_con_modelo,
                )

            # Se descarta cualquier texto intermedio (posible razonamiento):
            # solo se reenvían las llamadas a herramientas.
            mensajes.append(
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": uso.id,
                            "name": uso.nombre,
                            "input": dict(uso.entrada),
                        }
                        for uso in usos
                    ],
                }
            )
            resultados = []
            for uso in usos:
                if llamadas >= cfg.max_llamadas_herramientas:
                    raise _Fallo(CODIGO_LIMITE_LLAMADAS)
                llamadas += 1
                registrada = uso.nombre in registro
                texto, es_error = registro.ejecutar(uso.nombre, uso.entrada)

                if (
                    uso.nombre == HERRAMIENTA_CLASIFICADOR
                    and fuente.estado_clasificador() == "FALLO"
                ):
                    # El servicio de predicción falló: no se inventa nada ni
                    # se continúa como si hubiera funcionado.
                    raise _Fallo(CODIGO_CLASIFICADOR)

                observacion_id = None
                if es_error:
                    errores += 1
                    contenido = formatear_error_herramienta(texto)
                else:
                    observacion_id = f"obs_{len(observaciones) + 1}"
                    observaciones[observacion_id] = (uso.nombre, self._datos(texto))
                    contenido = envolver_observacion(uso.nombre, texto, observacion_id)
                traza.append(
                    {
                        "iteracion": iteracion,
                        "herramienta": uso.nombre if registrada else "desconocida",
                        "error": es_error,
                        "observacion": observacion_id,
                    }
                )
                resultados.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": uso.id,
                        "content": contenido,
                        "is_error": es_error,
                    }
                )
                if errores > cfg.max_errores_herramienta:
                    raise _Fallo(CODIGO_USO_INDEBIDO)
            mensajes.append({"role": "user", "content": resultados})

        raise _Fallo(CODIGO_LIMITE_ITERACIONES)

    # ------------------------------------------------------------------
    @staticmethod
    def _datos(texto: str) -> Any:
        try:
            return json.loads(texto)
        except ValueError:
            return None

    @staticmethod
    def _validar_respuesta(respuesta: Any) -> tuple:
        """Valida estrictamente la forma de la respuesta. -> (usos, texto)."""
        invalida = _Fallo(CODIGO_RESPUESTA_INVALIDA)
        if not isinstance(respuesta, RespuestaLLM):
            raise invalida
        contenido = respuesta.contenido
        if (
            not isinstance(contenido, tuple)
            or not 1 <= len(contenido) <= _MAX_BLOQUES
            or respuesta.motivo_parada not in ("tool_use", "end_turn")
        ):
            raise invalida

        usos: list = []
        textos: list = []
        ids: set = set()
        total = 0
        for bloque in contenido:
            if isinstance(bloque, BloqueTexto):
                if not isinstance(bloque.texto, str):
                    raise invalida
                total += len(bloque.texto)
                textos.append(bloque.texto)
            elif isinstance(bloque, BloqueUsoHerramienta):
                if (
                    not isinstance(bloque.id, str)
                    or not _PATRON_USO_ID.match(bloque.id)
                    or bloque.id in ids
                    or not isinstance(bloque.nombre, str)
                    or not _PATRON_NOMBRE.match(bloque.nombre)
                    or not isinstance(bloque.entrada, Mapping)
                ):
                    raise invalida
                try:
                    if len(json.dumps(dict(bloque.entrada))) > _MAX_ENTRADA_JSON:
                        raise invalida
                except (TypeError, ValueError):
                    raise invalida from None
                ids.add(bloque.id)
                usos.append(bloque)
            else:  # cualquier otro tipo de bloque (p. ej. «thinking»)
                raise invalida
            if total > _MAX_TEXTO_RESPUESTA:
                raise invalida

        if usos:
            if respuesta.motivo_parada != "tool_use":
                raise invalida
            return tuple(usos), ""
        texto = "\n".join(textos).strip()
        if respuesta.motivo_parada != "end_turn" or not texto:
            raise invalida
        return (), texto

    # -- evidencias verificables ---------------------------------------
    @staticmethod
    def _resolver_campo(datos: Any, campo: str) -> Any:
        """Valor (hoja) en la ruta ``campo`` de la observación, o _Fallo."""
        actual = datos
        for segmento in campo.split("."):
            if isinstance(actual, dict):
                if segmento not in actual:
                    raise _Fallo(CODIGO_EVIDENCIA_NO_VERIFICABLE)
                actual = actual[segmento]
            elif isinstance(actual, list):
                if not segmento.isdigit() or int(segmento) >= len(actual):
                    raise _Fallo(CODIGO_EVIDENCIA_NO_VERIFICABLE)
                actual = actual[int(segmento)]
            else:
                raise _Fallo(CODIGO_EVIDENCIA_NO_VERIFICABLE)
        if isinstance(actual, (dict, list)):  # solo se citan valores sueltos
            raise _Fallo(CODIGO_EVIDENCIA_NO_VERIFICABLE)
        return actual

    @staticmethod
    def _coincide(citado: Any, real: Any) -> bool:
        if citado is None or real is None:
            return citado is None and real is None
        if isinstance(citado, bool) or isinstance(real, bool):
            return isinstance(citado, bool) and isinstance(real, bool) and citado == real
        if isinstance(citado, (int, float)) and isinstance(real, (int, float)):
            return math.isclose(citado, real, rel_tol=0.0, abs_tol=1e-6)
        return isinstance(citado, str) and isinstance(real, str) and citado == real

    def _verificar_evidencias(self, rec: RecomendacionAgente, observaciones: dict) -> tuple:
        """-> (evidencias verificadas, cantidad de citas de texto de usuario omitidas)."""
        verificadas = []
        omitidas = 0
        for evidencia in rec.evidencias:
            registro = observaciones.get(evidencia.observacion)
            if registro is None:
                raise _Fallo(CODIGO_EVIDENCIA_NO_VERIFICABLE)  # observación inexistente
            herramienta, datos = registro
            real = self._resolver_campo(datos, evidencia.campo)  # ruta inexistente: fallo
            coincide = self._coincide(evidencia.valor, real)
            if evidencia.campo.split(".")[-1] in CAMPOS_TEXTO_LIBRE:
                # Texto de usuario: solo se admite una cita corta y exacta; si
                # es larga o inexacta se omite en lugar de fallar el análisis.
                if (
                    not coincide
                    or not isinstance(real, str)
                    or len(real) > MAX_DATO_EVIDENCIA
                ):
                    omitidas += 1
                    continue
            elif not coincide:
                raise _Fallo(CODIGO_EVIDENCIA_NO_VERIFICABLE)
            # Lo guardado lo deriva el servidor: herramienta y valor reales.
            verificadas.append(
                EvidenciaVerificada(
                    observacion=evidencia.observacion,
                    herramienta=herramienta,
                    campo=evidencia.campo,
                    valor=real,
                )
            )
        return verificadas, omitidas

    def _construir_resultado(
        self,
        texto: str,
        observaciones: dict,
        iteracion: int,
        llamadas: int,
        traza: list,
        triaje_con_modelo: bool = False,
    ) -> dict:
        try:
            rec = RecomendacionAgente.model_validate_json(texto)
        except ValidationError:
            raise _Fallo(CODIGO_RESPUESTA_INVALIDA) from None

        verificadas, omitidas = self._verificar_evidencias(rec, observaciones)

        if rec.recomendacion in ("APROBAR", "RECHAZAR"):
            consultadas = {h for h, _ in observaciones.values()}
            incidente_disponible = any(
                h == "obtener_incidente" and isinstance(d, dict) and d.get("disponible") is True
                for h, d in observaciones.values()
            )
            if (
                not _MINIMAS_PARA_DECIDIR.issubset(consultadas)
                or not incidente_disponible
                or not any(e.herramienta == HERRAMIENTA_CLASIFICADOR for e in verificadas)
            ):
                raise _Fallo(CODIGO_SIN_EVIDENCIA)

        return {
            "recomendacion": rec.recomendacion,
            "fundamentos": rec.fundamentos,
            "evidencias": [e.model_dump() for e in verificadas],
            "evidencias_omitidas": omitidas,
            "limitaciones": list(rec.limitaciones)
            + ([LIMITACION_CITAS_OMITIDAS.format(n=omitidas)] if omitidas else []),
            "requiere_decision_humana": True,
            "aviso": AVISO_RESULTADO,
            "metadatos": {
                "esquema": ESQUEMA_RESULTADO,
                "ruta": {"accion": ACCION_ANALIZAR, "triaje_con_modelo": triaje_con_modelo},
                "iteraciones": iteracion,
                "llamadas_herramientas": llamadas,
                "traza_herramientas": list(traza),
            },
        }
