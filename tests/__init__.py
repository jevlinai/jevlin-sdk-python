"""The suite is offline. A tripwire makes any socket connection or name lookup raise NetworkTripwire.

It is installed when this package is imported and covers every test. The acceptance test lifts it only in its
own setUp (and only when JEVLIN_ACCEPTANCE=1) and restores it in tearDown.
"""
import socket
import sys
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


def local_socketpair() -> tuple[socket.socket, socket.socket]:
    """A connected pair of sockets in this process. On Windows there is no native socketpair, so the pair is built
    over 127.0.0.1 here, calling the real connect for this one socket only: the tripwire stays on for every other
    caller and every other thread, and nothing is looked up."""
    if sys.platform != "win32":
        return socket.socketpair()
    real_connect = _REAL[0]  # socket.socket.connect as it was before the tripwire
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            real_connect(client, listener.getsockname())
            server, _ = listener.accept()
        except BaseException:
            client.close()
            raise
    if server.getpeername() != client.getsockname():  # someone else got in first
        server.close()
        client.close()
        raise ConnectionError("unexpected peer on the local socket pair")
    return server, client


_REAL_SOCKETPAIR = socket.socketpair


def _socketpair(*args: Any, **kwargs: Any) -> Any:
    """`socket.socketpair` with the tripwire lifted for this one call. Windows builds the pair over loopback (the
    stdlib fallback connects two sockets), and asyncio's event loop makes one with it; no other connection is let
    through, and the tripwire is put back as it was."""
    was_active = tripwire_active()
    lift_tripwire()
    try:
        return _REAL_SOCKETPAIR(*args, **kwargs)
    finally:
        if was_active:
            install_tripwire()


socket.socketpair = _socketpair
install_tripwire()
