"""The suite is offline. A tripwire makes any socket connection or name lookup raise NetworkTripwire.

It is installed when this package is imported and covers every test. The acceptance test lifts it only in its
own setUp (and only when JEVLIN_ACCEPTANCE=1) and restores it in tearDown.
"""
import socket
from typing import Any


class NetworkTripwire(BaseException):
    """A BaseException, so no `except Exception` (the transport's catch-all among them) can swallow it."""


def _no_network(*args: Any, **kwargs: Any) -> Any:
    raise NetworkTripwire("a test tried to use the network")


_NAMES = (
    (socket.socket, "connect"),
    (socket.socket, "connect_ex"),
    (socket, "create_connection"),
    (socket, "getaddrinfo"),
    (socket, "gethostbyname"),  # urllib's macOS proxy-bypass check resolves names with it
    (socket, "gethostbyname_ex"),
)
_REAL = [getattr(owner, name) for owner, name in _NAMES]


def install_tripwire() -> None:
    for owner, name in _NAMES:
        setattr(owner, name, _no_network)


def lift_tripwire() -> None:
    for (owner, name), real in zip(_NAMES, _REAL):
        setattr(owner, name, real)


def tripwire_active() -> bool:
    return all(getattr(owner, name) is _no_network for owner, name in _NAMES)


install_tripwire()
