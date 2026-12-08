"""Sesión de moderador desde el navegador (Etapa 4D).

Permite usar el área del moderador desde el frontend sin exponer el token
Bearer ni la contraseña en JavaScript:

  * Login con una contraseña PROPIA (SOCIALTOX_MODERATOR_PASSWORD), distinta
    del token Bearer y del secreto de sesión.
  * Cookie independiente de la del usuario (``socialtox_moderador``), HttpOnly,
    SameSite=Lax, Secure con HTTPS, ruta ``/api/moderador`` y duración
    limitada. Solo contiene un identificador aleatorio de sesión FIRMADO con
    itsdangerous (la misma librería que firma la cookie del usuario) usando
    SOCIALTOX_SESSION_SECRET con una sal propia: claves de firma separadas sin
    añadir secretos ni criptografía nueva. Nunca contiene la contraseña ni el
    token.
  * Sesiones del lado del servidor (RAM): el logout REVOCA la sesión, de modo
    que una copia de la cookie deja de servir aunque su firma siga siendo
    válida.
  * CSRF: toda operación con la cookie exige un Origin autorizado (lista
    cerrada en api.config) y la cabecera X-CSRF-Token ligada a la sesión. El
    login (sin sesión previa) exige Origin autorizado y cuerpo JSON.
  * Fuerza bruta: límite de intentos FALLIDOS por cliente y global.

Límites de la persistencia en RAM (documentados):
  * Reiniciar el proceso cierra todas las sesiones y borra los contadores de
    intentos (fallo seguro: hay que volver a entrar).
  * Solo sirve con un único proceso; con varios workers cada uno tendría su
    propio registro.
  * Como mucho MAX_SESIONES sesiones activas; al llenarse se descarta la más
    antigua.
"""

from __future__ import annotations

import hashlib
import math
import secrets
import threading
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from itsdangerous import BadSignature, URLSafeTimedSerializer

from api import config

NOMBRE_COOKIE = "socialtox_moderador"
RUTA_COOKIE = "/api/moderador"
CABECERA_CSRF = "X-CSRF-Token"
_SAL_FIRMA = "socialtox.sesion-moderador.v1"

DURACION_SESION = timedelta(hours=2)
MAX_SESIONES = 20

# Intentos FALLIDOS de login permitidos dentro de la ventana.
VENTANA_INTENTOS = timedelta(minutes=15)
MAX_FALLOS_POR_CLIENTE = 5
MAX_FALLOS_GLOBAL = 20
_MAX_CLIENTES = 1000
_MAX_LONGITUD_CLIENTE = 100

Reloj = Callable[[], datetime]


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


# ----------------------------------------------------------------------
# Registro de sesiones (RAM)
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class SesionModerador:
    sid: str
    moderador_id: str
    csrf: str
    creada: datetime
    expira: datetime


class RegistroSesiones:
    def __init__(
        self,
        *,
        reloj: Reloj = _ahora,
        duracion: timedelta = DURACION_SESION,
        max_sesiones: int = MAX_SESIONES,
    ) -> None:
        self._reloj = reloj
        self._duracion = duracion
        self._max = max_sesiones
        self._sesiones: "OrderedDict[str, SesionModerador]" = OrderedDict()
        self._lock = threading.Lock()

    @property
    def duracion(self) -> timedelta:
        return self._duracion

    def _purgar(self, ahora: datetime) -> None:
        for sid in [s for s, v in self._sesiones.items() if v.expira <= ahora]:
            del self._sesiones[sid]

    def crear(self, moderador_id: str) -> SesionModerador:
        with self._lock:
            ahora = self._reloj()
            self._purgar(ahora)
            while len(self._sesiones) >= self._max:
                self._sesiones.popitem(last=False)  # la más antigua
            sesion = SesionModerador(
                sid=secrets.token_urlsafe(32),
                moderador_id=moderador_id,
                csrf=secrets.token_urlsafe(32),
                creada=ahora,
                expira=ahora + self._duracion,
            )
            self._sesiones[sesion.sid] = sesion
            return sesion

    def obtener(self, sid: str) -> Optional[SesionModerador]:
        with self._lock:
            sesion = self._sesiones.get(sid)
            if sesion is None:
                return None
            if sesion.expira <= self._reloj():
                del self._sesiones[sid]
                return None
            return sesion

    def revocar(self, sid: str) -> bool:
        with self._lock:
            return self._sesiones.pop(sid, None) is not None

    def revocar_todas(self) -> None:
        with self._lock:
            self._sesiones.clear()

    def activas(self) -> int:
        with self._lock:
            self._purgar(self._reloj())
            return len(self._sesiones)


# ----------------------------------------------------------------------
# Límite de intentos fallidos de login (RAM)
# ----------------------------------------------------------------------
class DemasiadosIntentosError(Exception):
    def __init__(self, reintentar_despues_segundos: int) -> None:
        super().__init__("Demasiados intentos fallidos.")
        self.reintentar_despues_segundos = reintentar_despues_segundos


class LimitadorIntentos:
    def __init__(
        self,
        *,
        reloj: Reloj = _ahora,
        ventana: timedelta = VENTANA_INTENTOS,
        max_por_cliente: int = MAX_FALLOS_POR_CLIENTE,
        max_global: int = MAX_FALLOS_GLOBAL,
    ) -> None:
        self._reloj = reloj
        self._ventana = ventana
        self._max_cliente = max_por_cliente
        self._max_global = max_global
        self._por_cliente: dict = {}
        self._global: deque = deque()
        self._lock = threading.Lock()

    def _purgar(self, cola: deque, ahora: datetime) -> None:
        while cola and cola[0] <= ahora - self._ventana:
            cola.popleft()

    def _espera(self, cola: deque, ahora: datetime) -> int:
        restante = (cola[0] + self._ventana - ahora).total_seconds()
        return max(1, math.ceil(restante))

    def comprobar(self, cliente: str) -> None:
        """Lanza DemasiadosIntentosError si el cliente o el total están bloqueados.
        Se comprueba ANTES de verificar la contraseña (aunque fuera correcta)."""
        with self._lock:
            ahora = self._reloj()
            self._purgar(self._global, ahora)
            cola = self._por_cliente.get(cliente)
            if cola is not None:
                self._purgar(cola, ahora)
                if len(cola) >= self._max_cliente:
                    raise DemasiadosIntentosError(self._espera(cola, ahora))
            if len(self._global) >= self._max_global:
                raise DemasiadosIntentosError(self._espera(self._global, ahora))

    def registrar_fallo(self, cliente: str) -> None:
        with self._lock:
            ahora = self._reloj()
            if cliente not in self._por_cliente and len(self._por_cliente) >= _MAX_CLIENTES:
                for clave, cola in list(self._por_cliente.items()):
                    self._purgar(cola, ahora)
                    if not cola:
                        del self._por_cliente[clave]
                if len(self._por_cliente) >= _MAX_CLIENTES:
                    cliente = "otros"  # sin memoria ilimitada: cubo compartido
            self._por_cliente.setdefault(cliente, deque()).append(ahora)
            self._global.append(ahora)

    def reiniciar(self, cliente: str) -> None:
        """Tras un login correcto se olvidan los fallos de ESE cliente."""
        with self._lock:
            self._por_cliente.pop(cliente, None)


# Instancias del proceso (las pruebas pueden sustituirlas con patch).
registro_sesiones = RegistroSesiones()
limitador_login = LimitadorIntentos()


def clave_cliente(request) -> str:
    host = getattr(getattr(request, "client", None), "host", None) or "desconocido"
    return str(host)[:_MAX_LONGITUD_CLIENTE]


# ----------------------------------------------------------------------
# Configuración y firma
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class ConfigSesion:
    password: str
    moderador_id: str
    secreto: str


def obtener_config_sesion() -> Optional[ConfigSesion]:
    """Configuración completa para usar la cookie, o None (fallo cerrado)."""
    password = config.obtener_password_moderador()
    moderador_id = config.obtener_moderador_id()
    try:
        secreto = config.obtener_session_secret()
    except config.ConfiguracionError:
        secreto = None
    if not (password and moderador_id and secreto):
        return None
    return ConfigSesion(password=password, moderador_id=moderador_id, secreto=secreto)


def _serializador(secreto: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secreto, salt=_SAL_FIRMA)


def firmar_sid(sid: str, secreto: str) -> str:
    return _serializador(secreto).dumps({"sid": sid})


def leer_sid(valor: Optional[str], secreto: str, max_age_segundos: int) -> Optional[str]:
    """sid de una cookie con firma válida y no caducada, o None."""
    if not valor or len(valor) > 512:
        return None
    try:
        datos = _serializador(secreto).loads(valor, max_age=max_age_segundos)
    except BadSignature:  # incluye SignatureExpired
        return None
    sid = datos.get("sid") if isinstance(datos, dict) else None
    return sid if isinstance(sid, str) and 0 < len(sid) <= 100 else None


def password_correcta(recibida: str, configurada: str) -> bool:
    """Comparación en tiempo constante (sobre resúmenes de longitud fija)."""
    a = hashlib.sha256(recibida.encode("utf-8")).digest()
    b = hashlib.sha256(configurada.encode("utf-8")).digest()
    return secrets.compare_digest(a, b)


def sesion_de_la_peticion(request, cfg: ConfigSesion) -> Optional[SesionModerador]:
    """Sesión válida (firma, caducidad y no revocada) de la cookie, o None."""
    duracion = registro_sesiones.duracion
    sid = leer_sid(
        request.cookies.get(NOMBRE_COOKIE), cfg.secreto, int(duracion.total_seconds())
    )
    if sid is None:
        return None
    sesion = registro_sesiones.obtener(sid)
    if sesion is None or sesion.moderador_id != cfg.moderador_id:
        return None  # p. ej. cambió el moderador configurado
    return sesion


# ----------------------------------------------------------------------
# CSRF: Origin y token
# ----------------------------------------------------------------------
def origen_permitido(request, *, exigir_origin: bool = False) -> bool:
    """Origin presente y en la lista cerrada. Sin Origin solo se acepta (y
    solo si no se exige) una petición del propio origen según el navegador
    (Sec-Fetch-Site: same-origin, p. ej. vía el proxy de Vite)."""
    origin = request.headers.get("origin")
    if origin is not None:
        return origin in config.ORIGENES_PERMITIDOS
    if exigir_origin:
        return False
    return request.headers.get("sec-fetch-site") == "same-origin"


def csrf_valido(request, sesion: SesionModerador) -> bool:
    recibido = request.headers.get(CABECERA_CSRF) or ""
    return secrets.compare_digest(recibido.encode("utf-8"), sesion.csrf.encode("utf-8"))


def es_https(request) -> bool:
    return request.url.scheme == "https"
