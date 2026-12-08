"""Esquemas (Pydantic) de lo que las herramientas devuelven al agente.

Reglas de diseño:
  - Estructura fija, tipos definidos y longitudes acotadas.
  - NO incluyen session_id, moderador_id, identificadores internos de
    incidentes/apelaciones, tokens ni datos de autenticación.
  - Solo describen el caso autorizado (una apelación y su sesión).
  - Al final: esquema de la RECOMENDACIÓN del agente (Etapa 2C), validado en
    modo estricto, sin ningún campo para razonamiento privado.

El texto procedente de usuarios (comentarios, motivo) es contenido NO
confiable: nunca debe tratarse como instrucciones (se reforzará en el prompt
de la Etapa 2C).
"""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Annotated, Literal, Optional, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from api.incidentes_store import MAX_INCIDENTES_POR_SESION, MAX_LONGITUD_COMENTARIO

MAX_MOTIVO = 1000
MAX_RESUMEN_COMENTARIO = 120
MAX_CATEGORIAS = 8

EstadoApelacion = Literal["PENDIENTE", "APROBADA", "RECHAZADA", "EXPIRADA"]


def acotar(texto, maximo: int) -> str:
    """Limpia caracteres de control y recorta a `maximo` caracteres."""
    limpio = "".join(
        " " if unicodedata.category(c) in ("Cc", "Cf") else c
        for c in str(texto or "")
    ).strip()
    if len(limpio) <= maximo:
        return limpio
    return limpio[: max(0, maximo - 1)].rstrip() + "…"


def _sin_control(valor: str) -> str:
    if any(unicodedata.category(c) in ("Cc", "Cf") for c in valor):
        raise ValueError("el texto contiene caracteres de control")
    return valor


def _probabilidades(valor: dict) -> dict:
    if len(valor) > MAX_CATEGORIAS:
        raise ValueError("demasiadas categorías")
    for clave, numero in valor.items():
        if not clave or len(clave) > 16:
            raise ValueError("nombre de categoría inválido")
        if not 0.0 <= numero <= 1.0:
            raise ValueError("probabilidad fuera de [0, 1]")
    return valor


Texto = Annotated[str, AfterValidator(_sin_control)]
Probabilidades = Annotated[dict[str, float], AfterValidator(_probabilidades)]


class _Vista(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ApelacionVista(_Vista):
    estado: EstadoApelacion
    motivo: Texto = Field(max_length=MAX_MOTIVO)
    fecha_creacion: datetime
    fecha_resolucion: Optional[datetime] = None
    resuelta: bool
    instantanea_utc: datetime
    aviso: str = Field(
        default="Estado al momento de iniciar el análisis; puede haber cambiado.",
        max_length=200,
    )


class IncidenteVista(_Vista):
    disponible: bool
    mensaje: Optional[str] = Field(default=None, max_length=200)
    comentario: Optional[Texto] = Field(default=None, max_length=MAX_LONGITUD_COMENTARIO)
    comentario_posiblemente_truncado: bool = False
    categoria: Optional[str] = Field(default=None, max_length=16)
    estado_moderacion: Optional[str] = Field(default=None, max_length=32)
    tipo_infraccion: Optional[str] = Field(default=None, max_length=32)
    numero_infraccion: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    fecha_incidente: Optional[datetime] = None
    fecha_fin_restriccion: Optional[datetime] = None
    duracion_aproximada_minutos: Optional[int] = Field(default=None, ge=0, le=100_000)
    minutos_segun_politica: Optional[int] = Field(default=None, ge=0, le=100_000)
    coherente_con_politica: Optional[bool] = None


class ClasificacionVista(_Vista):
    disponible: bool
    mensaje: Optional[str] = Field(default=None, max_length=200)
    categoria: Optional[str] = Field(default=None, max_length=16)
    probabilidades: Optional[Probabilidades] = None
    probabilidad_categoria: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    segunda_categoria: Optional[str] = Field(default=None, max_length=16)
    margen: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    origen: str = Field(
        default="Valores guardados al registrar el incidente.", max_length=200
    )


class ResumenIncidente(_Vista):
    indice: int = Field(ge=1, le=MAX_INCIDENTES_POR_SESION)
    es_el_apelado: bool
    fecha: datetime
    categoria: str = Field(max_length=16)
    estado_moderacion: str = Field(max_length=32)
    tipo_infraccion: str = Field(max_length=32)
    numero_infraccion: int = Field(ge=0, le=1_000_000)
    comentario_resumido: Texto = Field(max_length=MAX_RESUMEN_COMENTARIO)


class HistorialVista(_Vista):
    total_incidentes: int = Field(ge=0, le=MAX_INCIDENTES_POR_SESION)
    limite_historial: int = Field(ge=1)
    incidentes: list[ResumenIncidente] = Field(max_length=MAX_INCIDENTES_POR_SESION)
    infracciones: int = Field(ge=0, le=1_000_000)
    advertencias_vulgaridad: int = Field(ge=0, le=1_000_000)
    nota_alcance: str = Field(max_length=300)


NOTA_ALCANCE_HISTORIAL = (
    "Solo se conservan incidentes que fueron infracciones (máximo por sesión "
    "indicado en limite_historial); los comentarios permitidos y cada "
    "advertencia vulgar individual no se guardan."
)


class ReevaluacionVista(_Vista):
    categoria_reevaluada: str = Field(max_length=16)
    probabilidades: Probabilidades
    margen: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    categoria_original: Optional[str] = Field(default=None, max_length=16)
    coincide_categoria: Optional[bool] = None
    diferencia_maxima_probabilidad: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    posible_truncamiento: bool
    aviso: str = Field(
        default=(
            "Es el mismo clasificador sobre el mismo texto: NO es evidencia "
            "independiente; solo sirve para detectar truncamiento o cambios "
            "del modelo."
        ),
        max_length=300,
    )


class PoliticaVista(_Vista):
    minutos_por_infraccion: dict[str, int]
    limite_advertencias_vulgaridad: int = Field(ge=1, le=1000)
    nota: str = Field(max_length=300)


# ----------------------------------------------------------------------
# Recomendación del agente (Etapa 2C)
# ----------------------------------------------------------------------
Recomendacion = Literal["APROBAR", "RECHAZAR", "INSUFICIENTE"]
NombreHerramienta = Literal[
    "obtener_apelacion",
    "obtener_incidente",
    "obtener_clasificacion_original",
    "obtener_historial_sesion",
    "reevaluar_comentario",
    "consultar_politica_sancion",
]

MAX_FUNDAMENTOS = 800
MAX_DATO_EVIDENCIA = 250  # máximo de un texto de usuario aceptado como evidencia
MAX_VALOR_CITADO = 1000  # máximo que el modelo puede escribir en una cita
MAX_LIMITACION = 300
MAX_EVIDENCIAS = 8
MAX_LIMITACIONES = 8


class _Estricta(BaseModel):
    """Entrada del LLM: tipos estrictos, sin campos extra, inmutable."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class Evidencia(_Estricta):
    """Cita verificable: una observación del servidor, un campo y su valor.

    El modelo cita el identificador de una observación que el SERVIDOR generó
    (``obs_N``), la ruta de un campo de esa observación y el valor que leyó.
    El servidor comprueba los tres contra lo que la herramienta devolvió.
    """

    observacion: str = Field(pattern=r"^obs_[0-9]{1,3}$")
    campo: str = Field(
        pattern=r"^[A-Za-z0-9_]{1,40}(\.[A-Za-z0-9_]{1,40}){0,5}$", max_length=80
    )
    valor: Optional[Union[bool, int, float, str]]

    @field_validator("valor")
    @classmethod
    def _valor_acotado(cls, valor):
        if isinstance(valor, str):
            _sin_control(valor)
            if len(valor) > MAX_VALOR_CITADO:
                raise ValueError("valor demasiado largo")
        return valor


class EvidenciaVerificada(_Vista):
    """Evidencia ya comprobada por el servidor (lo que se guarda)."""

    observacion: str
    herramienta: NombreHerramienta
    campo: str
    valor: Optional[Union[bool, int, float, str]]


AccionInteraccion = Literal["ANALIZAR", "SOLICITAR_INFORMACION", "FUERA_DE_ALCANCE"]


class DecisionInteraccion(_Estricta):
    """Decisión de triaje del modelo ante una solicitud (NO es una
    recomendación sobre la apelación ni un estado de apelación/análisis)."""

    accion: AccionInteraccion


class RecomendacionAgente(_Estricta):
    """Recomendación para el moderador. El agente SOLO recomienda.

    No existe ningún campo para razonamiento privado o cadena de
    pensamiento: ``extra="forbid"`` rechaza cualquier campo adicional.
    """

    recomendacion: Recomendacion
    fundamentos: Texto = Field(min_length=10, max_length=MAX_FUNDAMENTOS)
    evidencias: tuple[Evidencia, ...] = Field(max_length=MAX_EVIDENCIAS)
    limitaciones: tuple[
        Annotated[Texto, Field(min_length=3, max_length=MAX_LIMITACION)], ...
    ] = Field(max_length=MAX_LIMITACIONES)

    @model_validator(mode="after")
    def _coherencia(self) -> "RecomendacionAgente":
        if self.recomendacion in ("APROBAR", "RECHAZAR") and not self.evidencias:
            raise ValueError("APROBAR/RECHAZAR exige al menos una evidencia")
        if self.recomendacion == "INSUFICIENTE" and not self.limitaciones:
            raise ValueError("INSUFICIENTE exige indicar las limitaciones")
        return self
