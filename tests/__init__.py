"""Salvaguardas globales de la suite (Etapa 2E).

La suite NUNCA debe contactar con Internet ni con Anthropic:
  * la integración real queda desactivada aunque un .env local la habilite;
  * se bloquean las conexiones de socket a cualquier host que no sea loopback
    (el loopback se permite porque algunos bucles de eventos de Windows lo usan
    internamente).
"""

import os
import socket

os.environ["SOCIALTOX_ANTHROPIC_ENABLED"] = "false"

_LOOPBACK = {"127.0.0.1", "::1", "localhost", "0.0.0.0"}
INTENTOS_DE_RED_BLOQUEADOS: list = []


def _es_loopback(direccion) -> bool:
    if isinstance(direccion, tuple) and direccion:
        return str(direccion[0]) in _LOOPBACK
    return not isinstance(direccion, tuple)  # AF_UNIX u otros: sin red


def _bloquear(original_connect):
    def connect(self, direccion, *a, **kw):
        if not _es_loopback(direccion):
            INTENTOS_DE_RED_BLOQUEADOS.append(repr(direccion)[:60])
            raise OSError("Red bloqueada en las pruebas.")
        return original_connect(self, direccion, *a, **kw)

    return connect


socket.socket.connect = _bloquear(socket.socket.connect)
socket.socket.connect_ex = (
    lambda self, direccion, _o=socket.socket.connect_ex: (
        _o(self, direccion) if _es_loopback(direccion) else 1
    )
)
_gai = socket.getaddrinfo


def _getaddrinfo(host, *a, **kw):
    if host not in _LOOPBACK and host is not None:
        INTENTOS_DE_RED_BLOQUEADOS.append(str(host)[:60])
        raise socket.gaierror("Resolución de nombres bloqueada en las pruebas.")
    return _gai(host, *a, **kw)


socket.getaddrinfo = _getaddrinfo
