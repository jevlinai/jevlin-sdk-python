"""The environment's tests run offline: importing this package makes any socket connection or name lookup raise
NetworkTripwire, so no test can reach the Jevlin API or a model."""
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
    (socket, "gethostbyname"),
    (socket, "gethostbyname_ex"),
)

for _owner, _name in _NAMES:
    setattr(_owner, _name, _no_network)


def tripwire_active() -> bool:
    return all(getattr(owner, name) is _no_network for owner, name in _NAMES)
