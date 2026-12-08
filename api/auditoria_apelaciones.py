"""Auditoría en memoria (RAM) de la Etapa 4F.

Dos registros SEPARADOS:

* Recomendaciones de la IA: lo que sugirió el agente (decisión sugerida,
  justificación sugerida, evidencias verificadas por el servidor,
  limitaciones, proveedor/modelo). Nunca el razonamiento privado del modelo.
* Decisiones humanas: lo que decidió el moderador (decisión definitiva,
  justificación, identificador del moderador, fecha y, si la citó, la
  recomendación de referencia), aunque contradiga a la IA.

Sin persistencia en disco: se pierde al reiniciar el proceso. Los registros
están acotados (se descartan los más antiguos) para no crecer sin límite.
Solo el servidor crea recomendaciones: un ``recomendacion_id`` enviado por el
cliente solo se acepta si existe aquí y pertenece a la misma apelación.
"""

from __future__ import annotations

import copy
import re
import unicodedata
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Optional

MAX_REGISTROS = 1000

SUFICIENTE = "SUFICIENTE"
LIMITADA = "LIMITADA"
INSUFICIENTE = "INSUFICIENTE"

ORIGEN_RESOLUCION = "RESOLUCION"

# Decisión sugerida por la IA -> estado definitivo equivalente.
_EQUIVALENCIA = {"APROBAR": "APROBADA", "RECHAZAR": "RECHAZADA"}

CRITERIO_SUFICIENCIA = (
    "Calculado por el servidor, sin puntuaciones: INSUFICIENTE si el agente no "
    "pudo respaldar una decisión; LIMITADA si sugiere una decisión pero hay "
    "evidencias descartadas por no verificables o limitaciones declaradas; "
    "SUFICIENTE si la sugerencia se apoya solo en evidencias verificadas y sin "
    "limitaciones."
)

# ------------------------------------------------------------ borrador
# La justificación sugerida es un BORRADOR editable que el moderador puede
# enviar al usuario. Se deriva de los "fundamentos" del agente, pero el
# servidor descarta de forma determinista toda frase con detalles técnicos
# (cifras, probabilidades, márgenes, clasificador, historial, política
# interna, identificadores...), aunque el prompt ya lo pide.
MAX_SUGERENCIA_FRASES = 3
MAX_SUGERENCIA_CARACTERES = 400

# Términos (sin tildes, en minúsculas) que delatan detalles técnicos o internos.
_TERMINOS_TECNICOS = (
    "probabilidad", "porcentaje", "margen", "metrica", "puntuacion", "score",
    "confianza", "umbral", "clasificador", "reevalu", "categoria", "modelo",
    "algoritmo", "herramienta", "observacion", "obs_", "agente",
    "inteligencia artificial", "infracciones", "anteriores", "previas",
    "historial", "reincid", "politica", "razonamiento", "interno", "interna",
    "confidencial", "json",
)
_PATRON_IA = re.compile(r"\bia\b")
_PATRON_CODIGOS = re.compile(r"\b(?:OFG|OFP|NOE)\b")
_PATRON_FRASES = re.compile(r"(?<=[.!?])\s+")

# Si no queda ninguna frase apta: borrador genérico y fiel a la decisión
# sugerida (no afirma hechos del caso). Para INSUFICIENTE no hay borrador.
SUGERENCIA_GENERICA = {
    "APROBAR": (
        "Tras revisar tu apelación, consideramos que el comentario no justificaba "
        "la restricción, por lo que se levanta."
    ),
    "RECHAZAR": (
        "Tras revisar tu apelación, consideramos que el comentario no respeta las "
        "normas de convivencia de la comunidad, por lo que se mantiene la restricción."
    ),
}


def _sin_tildes(texto: str) -> str:
    descompuesto = unicodedata.normalize("NFD", texto)
    return "".join(c for c in descompuesto if not unicodedata.combining(c)).lower()


def _frase_tecnica(frase: str) -> bool:
    if any(c.isdigit() for c in frase) or "%" in frase or _PATRON_CODIGOS.search(frase):
        return True
    plano = _sin_tildes(frase)
    return bool(_PATRON_IA.search(plano)) or any(t in plano for t in _TERMINOS_TECNICOS)


def redactar_justificacion_sugerida(fundamentos: Any, decision_sugerida: Optional[str]) -> str:
    """Borrador breve y en lenguaje claro para la justificación del moderador.

    * INSUFICIENTE (o sin decisión sugerida): "" (no hay borrador; el
      moderador redacta su propia justificación).
    * APROBAR / RECHAZAR: como máximo MAX_SUGERENCIA_FRASES frases no
      técnicas de los fundamentos, hasta MAX_SUGERENCIA_CARACTERES; si no queda
      ninguna, el texto genérico de SUGERENCIA_GENERICA.
    """
    if decision_sugerida not in SUGERENCIA_GENERICA:
        return ""
    texto = " ".join(fundamentos.split()) if isinstance(fundamentos, str) else ""
    aptas = [f for f in _PATRON_FRASES.split(texto) if f and not _frase_tecnica(f)]
    borrador = ""
    for frase in aptas[:MAX_SUGERENCIA_FRASES]:
        candidato = f"{borrador} {frase}".strip()
        if len(candidato) > MAX_SUGERENCIA_CARACTERES:
            break
        borrador = candidato
    return borrador or SUGERENCIA_GENERICA[decision_sugerida]


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _conteo(valor) -> int:
    """`evidencias_omitidas` es un conteo entero (>= 0) en el resultado del agente."""
    if isinstance(valor, bool) or not isinstance(valor, int):
        return 0
    return max(0, valor)


def evaluar_suficiencia(resultado: dict) -> str:
    """Indicador cualitativo a partir de hechos comprobados por el servidor."""
    if resultado.get("recomendacion") not in _EQUIVALENCIA:
        return INSUFICIENTE
    if _conteo(resultado.get("evidencias_omitidas")) or resultado.get("limitaciones"):
        return LIMITADA
    return SUFICIENTE


@dataclass(frozen=True)
class RecomendacionIA:
    id: str
    apelacion_id: str
    clave_analisis: tuple
    decision_sugerida: Optional[str]  # APROBAR | RECHAZAR | None (insuficiente)
    suficiencia: str
    justificacion_sugerida: str
    evidencias: Any
    # Conteo (int) de citas de texto del usuario que el servidor no pudo
    # verificar exactamente y descartó. El agente no conserva las citas.
    evidencias_no_verificables: int
    limitaciones: Any
    fecha: datetime
    proveedor: Optional[str]
    modelo: Optional[str]


@dataclass(frozen=True)
class DecisionHumana:
    id: str
    apelacion_id: str
    decision: str  # APROBADA | RECHAZADA
    justificacion: Optional[str]
    moderador_id: str
    fecha: datetime
    origen: str
    recomendacion_id: Optional[str] = None
    decision_sugerida: Optional[str] = None
    coincide_con_ia: Optional[bool] = None


class RecomendacionNoValidaError(Exception):
    """recomendacion_id inexistente o de otra apelación."""


@dataclass
class RegistroAuditoria:
    max_registros: int = MAX_REGISTROS
    _recomendaciones: "OrderedDict[str, RecomendacionIA]" = field(default_factory=OrderedDict)
    _por_clave: dict = field(default_factory=dict)
    _decisiones: list = field(default_factory=list)
    _lock: Lock = field(default_factory=Lock)

    # ------------------------------------------------------------ IA
    def registrar_recomendacion(
        self,
        *,
        apelacion_id: str,
        clave_analisis: tuple,
        resultado: dict,
        proveedor: Optional[str],
        modelo: Optional[str],
    ) -> RecomendacionIA:
        """Idempotente por análisis: el mismo análisis (p. ej. servido desde
        caché) devuelve la misma recomendación, sin duplicarla."""
        with self._lock:
            existente = self._por_clave.get(clave_analisis)
            if existente is not None and existente in self._recomendaciones:
                return self._recomendaciones[existente]
            sugerida = resultado.get("recomendacion")
            rec = RecomendacionIA(
                id=str(uuid.uuid4()),
                apelacion_id=apelacion_id,
                clave_analisis=clave_analisis,
                decision_sugerida=sugerida if sugerida in _EQUIVALENCIA else None,
                suficiencia=evaluar_suficiencia(resultado),
                justificacion_sugerida=redactar_justificacion_sugerida(
                    resultado.get("fundamentos"), sugerida
                ),
                evidencias=copy.deepcopy(list(resultado.get("evidencias") or [])),
                evidencias_no_verificables=_conteo(resultado.get("evidencias_omitidas")),
                limitaciones=copy.deepcopy(list(resultado.get("limitaciones") or [])),
                fecha=_ahora(),
                proveedor=proveedor,
                modelo=modelo,
            )
            self._recomendaciones[rec.id] = rec
            self._por_clave[clave_analisis] = rec.id
            while len(self._recomendaciones) > self.max_registros:
                _, vieja = self._recomendaciones.popitem(last=False)
                self._por_clave.pop(vieja.clave_analisis, None)
            return rec

    def obtener_recomendacion(self, recomendacion_id) -> Optional[RecomendacionIA]:
        if not isinstance(recomendacion_id, str):
            return None
        with self._lock:
            return self._recomendaciones.get(recomendacion_id)

    def validar_referencia(self, recomendacion_id, apelacion_id) -> Optional[RecomendacionIA]:
        """None si no se citó; la recomendación si es de ESTA apelación."""
        if recomendacion_id is None:
            return None
        rec = self.obtener_recomendacion(recomendacion_id)
        if rec is None or rec.apelacion_id != apelacion_id:
            raise RecomendacionNoValidaError(
                "La recomendación indicada no existe para esta apelación."
            )
        return rec

    def recomendaciones(self, apelacion_id) -> list:
        with self._lock:
            return [r for r in self._recomendaciones.values() if r.apelacion_id == apelacion_id]

    # ------------------------------------------------------------ humano
    def registrar_decision(
        self,
        *,
        apelacion_id: str,
        decision: str,
        justificacion: Optional[str],
        moderador_id: str,
        origen: str,
        recomendacion: Optional[RecomendacionIA] = None,
        fecha: Optional[datetime] = None,
    ) -> DecisionHumana:
        sugerida = recomendacion.decision_sugerida if recomendacion else None
        registro = DecisionHumana(
            id=str(uuid.uuid4()),
            apelacion_id=apelacion_id,
            decision=decision,
            justificacion=justificacion,
            moderador_id=moderador_id,
            fecha=fecha or _ahora(),
            origen=origen,
            recomendacion_id=recomendacion.id if recomendacion else None,
            decision_sugerida=sugerida,
            coincide_con_ia=(_EQUIVALENCIA[sugerida] == decision) if sugerida else None,
        )
        with self._lock:
            self._decisiones.append(registro)
            if len(self._decisiones) > self.max_registros:
                del self._decisiones[: len(self._decisiones) - self.max_registros]
        return registro

    def decisiones(self, apelacion_id) -> list:
        with self._lock:
            return [d for d in self._decisiones if d.apelacion_id == apelacion_id]

    def reiniciar(self) -> None:
        with self._lock:
            self._recomendaciones.clear()
            self._por_clave.clear()
            self._decisiones.clear()


registro_auditoria = RegistroAuditoria()


# ------------------------------------------------------------ DTO
def _iso(fecha) -> Optional[str]:
    return fecha.isoformat() if fecha is not None else None


def dto_recomendacion(r: RecomendacionIA) -> dict:
    return {
        "recomendacion_id": r.id,
        "apelacion_id": r.apelacion_id,
        "decision_sugerida": r.decision_sugerida,
        "suficiencia": r.suficiencia,
        "criterio_suficiencia": CRITERIO_SUFICIENCIA,
        "justificacion_sugerida": r.justificacion_sugerida,
        # Evidencia: valores citados que el servidor comprobó en las herramientas.
        "evidencias": copy.deepcopy(r.evidencias),
        # No verificable: citas del modelo que el servidor no pudo comprobar.
        "evidencias_no_verificables": r.evidencias_no_verificables,
        "limitaciones": copy.deepcopy(r.limitaciones),
        "naturaleza": {
            "evidencias": "Datos verificados por el servidor en las herramientas.",
            "justificacion_sugerida": "Inferencia del modelo; no verificada.",
            "evidencias_no_verificables": "Número de citas del texto del usuario que el "
            "servidor no pudo verificar exactamente y descartó (no se consideran evidencia).",
        },
        "fecha": _iso(r.fecha),
        "proveedor": r.proveedor,
        "modelo": r.modelo,
        "requiere_decision_humana": True,
        "aviso": "Recomendación orientativa. La decisión final es siempre del moderador.",
    }


def dto_decision(d: DecisionHumana) -> dict:
    return {
        "decision_id": d.id,
        "apelacion_id": d.apelacion_id,
        "decision": d.decision,
        "justificacion": d.justificacion,
        "moderador_id": d.moderador_id,
        "fecha": _iso(d.fecha),
        "origen": d.origen,
        "recomendacion_id": d.recomendacion_id,
        "decision_sugerida": d.decision_sugerida,
        "coincide_con_ia": d.coincide_con_ia,
    }
