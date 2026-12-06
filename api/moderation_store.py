
from datetime import datetime, timedelta, timezone
from threading import RLock


class ModerationStore:
    def __init__(self):
        # Protege todos los accesos a los diccionarios compartidos.
        # RLock: permite que un método protegido invoque a otro.
        self._lock = RLock()

        # Almacena las infracciones confirmadas por sesión.
        self.infracciones = {}

        # Almacena las restricciones temporales.
        self.restricciones = {}

        # Almacena las advertencias por lenguaje vulgar.
        self.advertencias_vulgaridad = {}

    # ==========================================
    # GESTIÓN DE INFRACCIONES
    # ==========================================    

    def registrar_infraccion(self, session_id):
        """Registra una infracción confirmada para una sesión."""

        with self._lock:
            if session_id not in self.infracciones:
                self.infracciones[session_id] = 0

            self.infracciones[session_id] += 1

            return self.infracciones[session_id]

    def obtener_infracciones(self, session_id):
        """Devuelve la cantidad de infracciones de una sesión."""

        with self._lock:
            return self.infracciones.get(session_id, 0)

    # ==========================================
    # GESTIÓN DE ADVERTENCIAS POR VULGARIDAD
    # ==========================================

    def registrar_advertencia_vulgaridad(self, session_id):
        """Registra una advertencia por lenguaje vulgar."""

        with self._lock:
            if session_id not in self.advertencias_vulgaridad:
                self.advertencias_vulgaridad[session_id] = 0

            self.advertencias_vulgaridad[session_id] += 1

            return self.advertencias_vulgaridad[session_id]

    def obtener_advertencias_vulgaridad(self, session_id):
        """Devuelve las advertencias acumuladas por vulgaridad."""

        with self._lock:
            return self.advertencias_vulgaridad.get(session_id, 0)

    def reiniciar_advertencias_vulgaridad(self, session_id):
        """Reinicia el contador después de alcanzar tres advertencias."""

        with self._lock:
            self.advertencias_vulgaridad[session_id] = 0

    # ==========================================
    # GESTIÓN DE RESTRICCIONES
    # ==========================================

    def aplicar_restriccion(self, session_id, minutos):
        """Establece una restricción temporal."""

        fecha_fin = datetime.now(timezone.utc) + timedelta(
            minutes=minutos
        )

        with self._lock:
            self.restricciones[session_id] = fecha_fin

        return fecha_fin

    def obtener_restriccion(self, session_id):
        """Devuelve la restricción activa, si existe."""

        with self._lock:
            fecha_fin = self.restricciones.get(session_id)

            if fecha_fin is None:
                return None

            if datetime.now(timezone.utc) >= fecha_fin:
                del self.restricciones[session_id]
                return None

            return fecha_fin

    def levantar_restriccion(self, session_id) -> bool:
        """Elimina solo la restricción activa de la sesión.

        Devuelve True si había una restricción vigente y se eliminó, False
        si no existía (o ya había vencido). No toca los contadores de
        infracciones ni de advertencias.
        """
        with self._lock:
            fecha_fin = self.restricciones.pop(session_id, None)

            return (
                fecha_fin is not None
                and datetime.now(timezone.utc) < fecha_fin
            )

    def levantar_restriccion_si(self, session_id, fecha_fin_esperada) -> bool:
        """Elimina la restricción solo si es exactamente la esperada.

        Comparar y eliminar ocurren dentro del mismo bloqueo (atómico), de
        modo que la comparación condicional protege frente a que la
        restricción haya sido sustituida por otra entre la validación del
        llamador y esta llamada: una restricción distinta nunca se elimina.
        Devuelve True si la eliminó; False si no existía, ya venció o fue
        reemplazada por otra con distinta fecha_fin. No toca contadores.

        Identidad de la restricción: hoy se identifica mediante la igualdad
        exacta de fecha_fin (con microsegundos); no existe un identificador
        propio de restricción. Limitación teórica de colisión: dos
        restricciones de la misma sesión con idéntica fecha_fin serían
        indistinguibles para este método.
        """
        if fecha_fin_esperada is None:
            return False

        with self._lock:
            actual = self.restricciones.get(session_id)

            if (
                actual is None
                or actual != fecha_fin_esperada
                or datetime.now(timezone.utc) >= actual
            ):
                return False

            del self.restricciones[session_id]
            return True


# Instancia compartida del almacenamiento.
moderation_store = ModerationStore()
