"""Almacenamiento en memoria (RAM) de las apelaciones de restricciones.

Una apelación se asocia al *incidente* que originó una restricción
(IncidenteModeracion.id, estado RESTRINGIDO). Ese id identifica de forma única
a la restricción: cada restricción nueva genera un incidente nuevo.

Reglas:
  - Solo se apela la restricción ACTIVA de la sesión (la del último incidente
    restringido, cuya fecha_fin coincide con la restricción vigente).
  - Una restricción admite una sola apelación (aunque sea rechazada).
  - Una apelación solo se resuelve una vez (PENDIENTE -> APROBADA/RECHAZADA).
  - Si la restricción deja de estar vigente (venció, fue levantada o llegó
    una nueva) mientras la apelación está PENDIENTE, esta pasa a EXPIRADA
    (con fecha_resolucion y SIN moderador). Se evalúa de forma perezosa en
    cada consulta/resolución; no hay hilos en segundo plano.
  - Estados terminales: APROBADA, RECHAZADA y EXPIRADA.
  - Toda APROBACIÓN pasa por aprobar(), que levanta la restricción de forma
    condicional (ModerationStore.levantar_restriccion_si) y marca APROBADA
    solo si el levantamiento tuvo éxito; si no, la apelación queda EXPIRADA.
    resolver() solo admite RECHAZADA.
  - Nunca se tocan los contadores de infracciones ni de advertencias.

Bloqueos (orden único, sin interbloqueo): apelaciones -> moderación o
incidentes. ModerationStore e IncidentesStore usan sus propios RLock y nunca
llaman de vuelta a este módulo, así que ningún camino adquiere los locks en
orden inverso.

Aprobación atómica: aprobar() mantiene el RLock de apelaciones durante toda la
coordinación y delega la decisión crítica en levantar_restriccion_si(), que
compara y elimina bajo el lock de moderación. Así, una restricción nueva
aplicada concurrentemente (otro hilo en /api/analizar) nunca es borrada: su
fecha_fin no coincide. Limitación: crear() y la expiración perezosa comprueban
la vigencia y actúan en pasos separados (la vigencia puede cambiar justo
después de comprobarla); en aprobar() el paso crítico sí es atómico.

Límites: motivo de 1 a 1000 caracteres; máximo 50 apelaciones por sesión.
No se escriben motivos ni datos personales en logs.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from threading import RLock
from typing import Optional

from api.incidentes_store import incidentes_store as _incidentes_global
from api.moderation_store import moderation_store as _moderation_global

PENDIENTE = "PENDIENTE"
APROBADA = "APROBADA"
RECHAZADA = "RECHAZADA"
EXPIRADA = "EXPIRADA"
ESTADOS = (PENDIENTE, APROBADA, RECHAZADA, EXPIRADA)
MAX_LONGITUD_ID = 128

MAX_LONGITUD_MOTIVO = 1000
MAX_LONGITUD_MODERADOR = 100
MAX_APELACIONES_POR_SESION = 50
MAX_LONGITUD_JUSTIFICACION = 1000
# Historial del moderador: solo las resoluciones más recientes.
MAX_RESUELTAS_LISTADO = 100
ESTADOS_TERMINALES = (APROBADA, RECHAZADA, EXPIRADA)

# Motivo de una EXPIRADA (solo se registra lo que se puede afirmar):
#   * VENCIDA: la sanción apelada llegó a su fecha_fin; fecha_expiracion es
#     esa fecha_fin (dato del incidente, no la hora en que se detectó).
#   * REEMPLAZADA: llegó una sanción posterior; fecha_expiracion es la fecha
#     del incidente que la reemplazó.
#   * NO_VIGENTE: la restricción dejó de estar vigente por otra causa (o el
#     incidente ya no está en el historial limitado): sin fecha_expiracion.
EXPIRACION_VENCIDA = "RESTRICCION_VENCIDA"
EXPIRACION_REEMPLAZADA = "RESTRICCION_REEMPLAZADA"
EXPIRACION_NO_VIGENTE = "RESTRICCION_NO_VIGENTE"


class ApelacionError(Exception):
    """Error base de reglas de negocio de apelaciones."""


class MotivoInvalidoError(ApelacionError):
    pass


class RestriccionNoApelableError(ApelacionError):
    """No existe, no es de esta sesión, no está activa o no es la vigente."""


class ApelacionDuplicadaError(ApelacionError):
    pass


class LimiteApelacionesError(ApelacionError):
    pass


class ApelacionNoEncontradaError(ApelacionError):
    pass


class ApelacionYaResueltaError(ApelacionError):
    pass


class ApelacionExpiradaError(ApelacionError):
    """La restricción ya no está vigente; la apelación quedó EXPIRADA."""


class IdentificadorInvalidoError(ApelacionError):
    pass


class DecisionInvalidaError(ApelacionError):
    pass


class JustificacionInvalidaError(ApelacionError):
    """Justificación definitiva vacía, solo espacios, demasiado larga o no texto."""


@dataclass(frozen=True)
class Apelacion:
    id: str
    session_id: str
    incidente_id: str
    motivo: str
    estado: str
    fecha_creacion: datetime
    fecha_resolucion: Optional[datetime] = None
    moderador_id: Optional[str] = None
    # Etapa 4F: justificación definitiva del moderador (obligatoria al
    # resolver; None solo mientras la apelación no está resuelta o expiró).
    justificacion: Optional[str] = None
    # Solo en EXPIRADAS (None en el resto). fecha_resolucion de una EXPIRADA
    # es el momento en que el sistema registró la expiración (evaluación
    # perezosa); fecha_expiracion es el momento real, si se conoce.
    motivo_expiracion: Optional[str] = None
    fecha_expiracion: Optional[datetime] = None


class ApelacionesStore:
    def __init__(self, moderation_store=None, incidentes_store=None):
        self._moderation = moderation_store or _moderation_global
        self._incidentes = incidentes_store or _incidentes_global
        self._lock = RLock()
        self._por_id: dict[str, Apelacion] = {}
        self._por_sesion: dict[str, list[str]] = {}
        # incidente_id -> apelacion_id (una apelación por restricción).
        self._por_incidente: dict[str, str] = {}

    # ------------------------------------------------------------------
    @staticmethod
    def _id_valido(valor) -> bool:
        return (
            isinstance(valor, str)
            and bool(valor.strip())
            and len(valor) <= MAX_LONGITUD_ID
        )

    def crear(self, session_id, incidente_id, motivo) -> Apelacion:
        if not self._id_valido(session_id) or not self._id_valido(
            incidente_id
        ):
            raise IdentificadorInvalidoError(
                "session_id e incidente_id deben ser identificadores "
                "no vacíos."
            )
        motivo = (motivo or "").strip() if isinstance(motivo, str) else ""
        if not motivo or len(motivo) > MAX_LONGITUD_MOTIVO:
            raise MotivoInvalidoError(
                f"El motivo debe tener entre 1 y {MAX_LONGITUD_MOTIVO} caracteres."
            )

        with self._lock:
            self._validar_restriccion_activa(session_id, incidente_id)

            if incidente_id in self._por_incidente:
                raise ApelacionDuplicadaError(
                    "Esta restricción ya tiene una apelación."
                )

            ids = self._por_sesion.setdefault(session_id, [])
            if len(ids) >= MAX_APELACIONES_POR_SESION:
                raise LimiteApelacionesError(
                    "Se alcanzó el máximo de apelaciones de la sesión."
                )

            apelacion = Apelacion(
                id=str(uuid.uuid4()),
                session_id=session_id,
                incidente_id=incidente_id,
                motivo=motivo,
                estado=PENDIENTE,
                fecha_creacion=datetime.now(timezone.utc),
            )
            self._por_id[apelacion.id] = apelacion
            ids.append(apelacion.id)
            self._por_incidente[incidente_id] = apelacion.id
            return apelacion

    def _restriccion_vigente(self, session_id, incidente_id) -> bool:
        """True si el incidente es el de la restricción activa de la sesión."""
        incidente = self._incidentes.ultimo_restringido(session_id)
        activa = self._moderation.obtener_restriccion(session_id)

        return (
            incidente is not None
            and incidente.id == incidente_id
            and activa is not None
            and incidente.fecha_fin_restriccion == activa
        )

    def _validar_restriccion_activa(self, session_id, incidente_id):
        """Debe llamarse con el lock tomado."""
        if not self._restriccion_vigente(session_id, incidente_id):
            raise RestriccionNoApelableError(
                "No hay una restricción activa que se pueda apelar."
            )

    def _causa_expiracion(self, apelacion, ahora) -> tuple[str, Optional[datetime]]:
        """(motivo, fecha real o None) de una apelación cuya restricción dejó
        de estar vigente. Solo lectura; debe llamarse con el lock tomado."""
        incidentes = self._incidentes.historial(apelacion.session_id)  # antiguo -> reciente
        indice = next(
            (n for n, i in enumerate(incidentes) if i.id == apelacion.incidente_id), None
        )
        if indice is not None:
            apelado = incidentes[indice]
            posterior = next(
                (i for i in incidentes[indice + 1:] if i.estado_moderacion == "RESTRINGIDO"),
                None,
            )
            if posterior is not None:
                return EXPIRACION_REEMPLAZADA, posterior.fecha_utc
            fin = apelado.fecha_fin_restriccion
            if fin is not None and fin <= ahora:
                return EXPIRACION_VENCIDA, fin
        return EXPIRACION_NO_VIGENTE, None

    def _expirar(self, apelacion, ahora) -> Apelacion:
        """Marca EXPIRADA (sin moderador ni justificación). Con el lock tomado."""
        motivo, fecha = self._causa_expiracion(apelacion, ahora)
        expirada = replace(
            apelacion,
            estado=EXPIRADA,
            fecha_resolucion=ahora,
            moderador_id=None,
            justificacion=None,
            motivo_expiracion=motivo,
            fecha_expiracion=fecha,
        )
        self._por_id[apelacion.id] = expirada
        return expirada

    def _actualizar(self, apelacion_id) -> Optional[Apelacion]:
        """Devuelve la apelación, pasándola a EXPIRADA si corresponde.

        Debe llamarse con el lock tomado. Una apelación terminal (APROBADA,
        RECHAZADA o EXPIRADA) nunca cambia de estado aquí.
        """
        apelacion = self._por_id.get(apelacion_id)
        if (
            apelacion is not None
            and apelacion.estado == PENDIENTE
            and not self._restriccion_vigente(
                apelacion.session_id, apelacion.incidente_id
            )
        ):
            apelacion = self._expirar(apelacion, datetime.now(timezone.utc))
        return apelacion

    # ------------------------------------------------------------------
    # Consultas por sesión (aisladas)
    # ------------------------------------------------------------------
    def consultar(self, session_id, apelacion_id) -> Optional[Apelacion]:
        """Devuelve la apelación solo si pertenece a la sesión."""
        with self._lock:
            apelacion = self._actualizar(apelacion_id)
            if apelacion is None or apelacion.session_id != session_id:
                return None
            return apelacion

    def historial(self, session_id) -> list[Apelacion]:
        """Apelaciones de la sesión, de la más antigua a la más reciente."""
        with self._lock:
            apelaciones = (
                self._actualizar(i)
                for i in self._por_sesion.get(session_id, ())
            )
            # Nunca devuelve None si una referencia interna no existiera.
            return [a for a in apelaciones if a is not None]

    # ------------------------------------------------------------------
    # Operaciones de moderador (sin filtro de sesión)
    # ------------------------------------------------------------------
    def obtener(self, apelacion_id) -> Optional[Apelacion]:
        with self._lock:
            return self._actualizar(apelacion_id)

    def restriccion_actual(self, apelacion_id) -> Optional[dict]:
        """Restricción VIGENTE AHORA en la sesión apelante (solo lectura).

        Distingue la sanción apelada (histórica, en el incidente) de la
        restricción actual de la sesión, que puede ser otra posterior:
          * vigente: hay una restricción activa en ModerationStore;
          * fecha_fin: su fin (None si no hay ninguna);
          * es_la_apelada: es exactamente la del incidente apelado (misma
            identidad que usa ``aprobar``: igualdad exacta de fecha_fin).
        Devuelve None si la apelación no existe. No modifica nada.
        """
        with self._lock:
            apelacion = self._actualizar(apelacion_id)
            if apelacion is None:
                return None
            fecha_fin = self._moderation.obtener_restriccion(apelacion.session_id)
            if fecha_fin is None:
                return {"vigente": False, "fecha_fin": None, "es_la_apelada": False}
            apelada = next(
                (
                    inc.fecha_fin_restriccion
                    for inc in self._incidentes.historial(apelacion.session_id)
                    if inc.id == apelacion.incidente_id
                ),
                None,
            )
            return {
                "vigente": True,
                "fecha_fin": fecha_fin,
                "es_la_apelada": apelada is not None and apelada == fecha_fin,
            }

    def listar_pendientes(self) -> list[Apelacion]:
        with self._lock:
            pendientes = [
                a
                for a in (self._actualizar(i) for i in list(self._por_id))
                if a.estado == PENDIENTE
            ]
        return sorted(pendientes, key=lambda a: a.fecha_creacion)

    def listar_resueltas(self, limite: int = MAX_RESUELTAS_LISTADO) -> list[Apelacion]:
        """APROBADAS y RECHAZADAS (resueltas por un moderador), de la
        resolución más reciente a la más antigua, como máximo ``limite``.
        Las EXPIRADAS no se incluyen: vencieron sin decisión humana."""
        limite = max(0, min(int(limite), MAX_RESUELTAS_LISTADO))
        with self._lock:
            resueltas = [
                a
                for a in (self._actualizar(i) for i in list(self._por_id))
                if a.estado in (APROBADA, RECHAZADA)
            ]
        resueltas.sort(key=lambda a: (a.fecha_resolucion, a.fecha_creacion), reverse=True)
        return resueltas[:limite]

    def listar_historial(self, limite: int = MAX_RESUELTAS_LISTADO) -> list[Apelacion]:
        """Historial terminal del moderador: APROBADAS, RECHAZADAS y EXPIRADAS
        (todo lo que ya no está pendiente), de la más reciente a la más
        antigua según fecha_resolucion (en una EXPIRADA, el momento en que se
        registró la expiración), como máximo ``limite``. Las PENDIENTES no se
        incluyen. Antes de filtrar se aplica la expiración perezosa, igual que
        en listar_pendientes. No toca restricciones ni contadores.
        Para solo decisiones humanas, ver listar_resueltas()."""
        limite = max(0, min(int(limite), MAX_RESUELTAS_LISTADO))
        with self._lock:
            terminales = [
                a
                for a in (self._actualizar(i) for i in list(self._por_id))
                if a.estado in ESTADOS_TERMINALES
            ]
        terminales.sort(key=lambda a: (a.fecha_resolucion, a.fecha_creacion), reverse=True)
        return terminales[:limite]

    @staticmethod
    def _moderador_valido(moderador_id) -> str:
        moderador = (
            moderador_id.strip() if isinstance(moderador_id, str) else ""
        )
        if not moderador or len(moderador) > MAX_LONGITUD_MODERADOR:
            raise DecisionInvalidaError("Identificador de moderador inválido.")
        return moderador

    @staticmethod
    def _justificacion_valida(justificacion) -> str:
        """Obligatoria: texto de 1 a 1000 caracteres tras strip (se guarda
        normalizada). None, vacía o solo espacios se rechazan."""
        if justificacion is None:
            raise JustificacionInvalidaError("La justificación es obligatoria.")
        if not isinstance(justificacion, str):
            raise JustificacionInvalidaError("La justificación debe ser texto.")
        texto = justificacion.strip()
        if not texto or len(texto) > MAX_LONGITUD_JUSTIFICACION:
            raise JustificacionInvalidaError(
                f"La justificación debe tener entre 1 y {MAX_LONGITUD_JUSTIFICACION} caracteres."
            )
        return texto

    def aprobar(self, apelacion_id, moderador_id, justificacion) -> Apelacion:
        """Aprueba una apelación PENDIENTE y levanta SU restricción.

        Si la restricción ya no es la apelada (venció, se levantó o fue
        reemplazada) la apelación queda EXPIRADA y se lanza
        ApelacionExpiradaError. No toca contadores ni otras sesiones.
        """
        if not self._id_valido(apelacion_id):
            raise IdentificadorInvalidoError("Identificador inválido.")
        moderador = self._moderador_valido(moderador_id)
        justificacion = self._justificacion_valida(justificacion)

        with self._lock:
            if apelacion_id not in self._por_id:
                raise ApelacionNoEncontradaError("Apelación no encontrada.")
            actual = self._actualizar(apelacion_id)  # puede pasar a EXPIRADA
            if actual.estado == EXPIRADA:
                raise ApelacionExpiradaError(
                    "La restricción ya no está vigente; la apelación expiró."
                )
            if actual.estado != PENDIENTE:
                raise ApelacionYaResueltaError(
                    "La apelación ya fue resuelta."
                )

            # El incidente apelado debe ser el de la última restricción.
            incidente = self._incidentes.ultimo_restringido(actual.session_id)
            fecha_fin = (
                incidente.fecha_fin_restriccion
                if incidente is not None
                and incidente.id == actual.incidente_id
                else None
            )

            ahora = datetime.now(timezone.utc)
            aprobada = replace(
                actual,
                estado=APROBADA,
                fecha_resolucion=ahora,
                moderador_id=moderador,
                justificacion=justificacion,
            )

            # Paso crítico atómico: comparar y eliminar en ModerationStore.
            if not self._moderation.levantar_restriccion_si(
                actual.session_id, fecha_fin
            ):
                self._expirar(actual, ahora)
                raise ApelacionExpiradaError(
                    "La restricción ya no está vigente; la apelación expiró."
                )

            self._por_id[apelacion_id] = aprobada
            return aprobada

    def resolver(self, apelacion_id, decision, moderador_id, justificacion) -> Apelacion:
        """Rechaza una apelación PENDIENTE. No toca restricciones.

        Solo admite RECHAZADA: toda aprobación debe pasar por aprobar().
        """
        if decision != RECHAZADA:
            raise DecisionInvalidaError(
                "resolver() solo admite RECHAZADA; use aprobar() para aprobar."
            )
        moderador = self._moderador_valido(moderador_id)
        justificacion = self._justificacion_valida(justificacion)

        with self._lock:
            if apelacion_id not in self._por_id:
                raise ApelacionNoEncontradaError("Apelación no encontrada.")
            # Re-comprueba la vigencia justo antes de aceptar la decisión.
            actual = self._actualizar(apelacion_id)
            if actual.estado == EXPIRADA:
                raise ApelacionExpiradaError(
                    "La restricción ya no está vigente; la apelación expiró."
                )
            if actual.estado != PENDIENTE:
                raise ApelacionYaResueltaError(
                    "La apelación ya fue resuelta."
                )
            resuelta = replace(
                actual,
                estado=decision,
                fecha_resolucion=datetime.now(timezone.utc),
                moderador_id=moderador,
                justificacion=justificacion,
            )
            self._por_id[apelacion_id] = resuelta
            return resuelta


apelaciones_store = ApelacionesStore()
