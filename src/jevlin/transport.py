"""The HTTP transport: `urllib.request`, HTTPS only, no redirects, the default verifying TLS context.

The Authorization header is added with `add_unredirected_header`. Nothing here prints or logs, and no header,
key or URL text is copied into an error. `request` raises only a fixed-text ValueError, for a request it will not
send (and the frame that raises it no longer holds the headers); every failure after that is returned as an
`HttpResponse`, never raised, so no foreign exception (whose args could hold a header) leaves the transport.

Each attempt has a deadline of `timeout_s`, from opening the connection to the last body byte (`timeout_s` is
also the socket timeout of each operation). A timer started just before the opener runs shuts down every socket
the attempt opened; the read or write in progress then fails and the attempt is `error="timeout"`. A body that
its framing shows was read in full (its Content-Length met, or its last chunk seen) is returned even if the timer
fired after the last byte; a close-delimited body cannot show that (a shutdown also looks like its end), so after
the timer fired it is a timeout.
"""
import contextlib
import http.client
import re
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from ._version import __version__

USER_AGENT = f"jevlin-python/{__version__}"
MAX_BODY_BYTES = 8 * 1024 * 1024
# A page of the rollout export may start a rollout until it holds 32 MiB, and one rollout's line may hold 64 MiB, so
# a page can come near 96 MiB; no other answer does.
MAX_EXPORT_BYTES = 128 * 1024 * 1024
_EXPORT_PATH = "/v1/rollouts/export"
MAX_TIMEOUT_S = 3600.0
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
_METHODS = ("GET", "POST", "DELETE")
_TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")  # an HTTP field name (RFC 9110 token)
_FIELD_VALUE = re.compile(r"[\x20-\x7e]*")
_DEADLINE_ATTR = "_jevlin_deadline"  # where a Request carries its attempt's deadline to the handler


@dataclass(frozen=True)
class HttpResponse:
    """`status` is None when no HTTP response arrived; `error` is then one of four fixed short texts:
    `timeout`, `connection failed`, `tls failed` or `request failed`. With a status, `error` is None, or
    `body too large` when the body passed its cap (`body_cap`; `body` is then empty)."""

    status: int | None
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)
    seconds: float = 0.0
    error: str | None = None


class Transport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout_s: float,
    ) -> HttpResponse: ...


class _Opener(Protocol):
    def open(self, fullurl: urllib.request.Request, /, *, timeout: float) -> Any: ...


def body_cap(method: str, url: str) -> int:
    """The most of a success body that is read: MAX_EXPORT_BYTES for the rollout export, else MAX_BODY_BYTES."""
    return MAX_EXPORT_BYTES if method == "GET" and urllib.parse.urlsplit(url).path.endswith(_EXPORT_PATH) else MAX_BODY_BYTES


def check_url(url: str, *, allow_loopback: bool) -> None:
    """HTTPS only. A loopback http URL (host 127.0.0.1 or localhost, with a port) only with allow_loopback.
    No userinfo. The messages never echo the URL."""
    if not isinstance(url, str) or not url or any(ord(c) <= 0x20 or ord(c) >= 0x7F for c in url):
        raise ValueError("the url must be printable ASCII with no spaces")
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise ValueError("the url cannot be parsed") from None
    if "@" in parts.netloc:
        raise ValueError("the url must have no userinfo")
    if not host:
        raise ValueError("the url must have a host")
    if parts.scheme == "https":
        return
    if parts.scheme == "http" and allow_loopback and host in _LOOPBACK_HOSTS and port is not None and 1 <= port <= 65535:
        return
    raise ValueError("only https urls are allowed")


def _request_problem(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout_s: float, allow_loopback: bool
) -> str | None:
    """Why the transport will not send this request (fixed text), or None. Never raises."""
    if not isinstance(method, str) or method not in _METHODS:
        return "unsupported method"
    try:
        check_url(url, allow_loopback=allow_loopback)
    except ValueError as e:
        return str(e)  # check_url's own fixed texts
    if body is not None and not isinstance(body, bytes):
        return "the body must be bytes"
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not 0 < timeout_s <= MAX_TIMEOUT_S:
        return "timeout_s must be above 0 and at most 3600"
    if not isinstance(headers, Mapping):
        return "headers must be a mapping"
    for name, value in headers.items():
        if not isinstance(name, str) or not _TOKEN.fullmatch(name):
            return "a header name is not an HTTP token"
        if not isinstance(value, str) or not _FIELD_VALUE.fullmatch(value):
            return "a header value must be printable ASCII"
    return None


def _kept_header(name: str) -> bool:
    return name in ("retry-after", "x-request-id", "content-type") or name.startswith("x-ratelimit-")


def _filter_headers(items: Any) -> dict[str, str]:
    kept: dict[str, str] = {}
    for k, v in items:
        name = str(k).lower()
        if _kept_header(name):
            kept[name] = str(v)  # a repeated header keeps the last
    return kept


def _stdlib_verify_flags(major_minor: tuple[int, int]) -> ssl.VerifyFlags:
    """The verify flags `create_default_context` adds on that Python: from 3.13, partial chains (a trusted
    intermediate is an anchor) and strict X.509 checks; none before."""
    if major_minor >= (3, 13):
        return ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    return ssl.VerifyFlags(0)


def _tls_context() -> ssl.SSLContext:
    """A verifying client context with the system's trust roots, built without `create_default_context`, which
    reads SSLKEYLOGFILE and opens that path (TLS secrets for traffic that carries the key would be written there,
    and a directory there makes the constructor raise). The key log stays unset; every other setting is the
    stdlib default context's on the running Python."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:  # the protocol's own defaults
        raise ssl.SSLError("the TLS client context does not verify certificates and host names")
    context.verify_flags |= _stdlib_verify_flags((sys.version_info[0], sys.version_info[1]))
    context.load_default_certs()
    return context


def _shut(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _Deadline:
    """One attempt's deadline. Each connection the attempt opens reports its sockets here; when the timer fires,
    `fire` shuts every one of them down, which ends the read or write in progress on it (on Windows a read ends
    when the next byte arrives, or at the socket timeout).

    It keeps a duplicate descriptor of each socket, taken when the socket appears, because the connection's own
    reference does not last: during a TLS handshake the plain socket's descriptor has already passed to the TLS
    socket, and once the headers are in urllib sets `conn.sock = None` while the body is still being read. A
    shutdown through any descriptor of a socket ends the connection for all of them.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._socks: list[socket.socket] = []
        self._fired = False
        self._stopped = False

    def watch(self, sock: socket.socket | None) -> None:
        """Called by a connection as soon as it has a socket; one that comes after the timer fired is shut down
        at once. Raises (and the attempt fails) if the socket cannot be duplicated: never an unwatched attempt."""
        if sock is None:
            return
        dup = socket.fromfd(sock.fileno(), sock.family, sock.type, sock.proto)
        with self._lock:
            if self._stopped:
                dup.close()
                return
            self._socks.append(dup)
            if self._fired:
                _shut(dup)

    def fire(self) -> None:
        """The timer's call: mark the attempt late and cut every socket it opened. Nothing once it stopped."""
        with self._lock:
            if self._stopped:
                return
            self._fired = True
            for dup in self._socks:
                _shut(dup)

    def stop(self) -> bool:
        """End the deadline (idempotent): a later firing does nothing and the duplicates are closed. True if the
        timer fired first."""
        with self._lock:
            if not self._stopped:
                self._stopped = True
                for dup in self._socks:
                    dup.close()
                self._socks.clear()
            return self._fired


def _late(deadline: _Deadline | None) -> bool:
    """Stop the deadline; True if it fired first (the failure, or a short body, is then a timeout)."""
    return deadline is not None and deadline.stop()


def _read_in_full(resp: object) -> bool:
    """True if http.client read the whole body by its framing: the Content-Length met (it counts down to 0 only
    as bytes arrive) or the last chunk seen (a cut chunked body raises instead). Never for a close-delimited body,
    whose end looks the same as the deadline's shutdown."""
    if not isinstance(resp, http.client.HTTPResponse):
        return False
    if resp.chunked:
        return resp.chunk_left is None and resp.isclosed()
    return resp.length == 0


def _short_of_its_length(resp: object) -> bool:
    """True if http.client's bounded read returned before the Content-Length was met (it does not raise)."""
    return (
        isinstance(resp, http.client.HTTPResponse)
        and not resp.chunked
        and resp.length is not None
        and resp.length > 0
    )


def _deadline_of(req: urllib.request.Request) -> _Deadline | None:
    found = getattr(req, _DEADLINE_ATTR, None)
    return found if isinstance(found, _Deadline) else None


def _report_sockets(conn: http.client.HTTPConnection, deadline: _Deadline) -> None:
    """Hook `conn` so the deadline gets its TCP socket as soon as it exists (a proxy tunnel and the TLS handshake
    can then be cut too) and its connected socket once `connect()` returns."""
    original = getattr(conn, "_create_connection", None)
    if callable(original):
        create: Callable[..., socket.socket] = original

        def create_and_report(*args: Any, **kwargs: Any) -> socket.socket:
            sock = create(*args, **kwargs)
            try:
                deadline.watch(sock)
            except BaseException:
                sock.close()
                raise
            return sock

        setattr(conn, "_create_connection", create_and_report)
    connect = conn.connect

    def connect_and_report() -> None:
        connect()
        deadline.watch(conn.sock)

    setattr(conn, "connect", connect_and_report)


def _connection_factory(
    cls: type[http.client.HTTPConnection], deadline: _Deadline | None
) -> Callable[..., http.client.HTTPConnection]:
    """What `do_open` calls to make a connection: `cls`, with each socket it opens reported to `deadline`."""

    def make(host: str, /, **kwargs: Any) -> http.client.HTTPConnection:
        conn = cls(host, **kwargs)
        if deadline is not None:
            _report_sockets(conn, deadline)
        return conn

    return make


class _HTTPSHandler(urllib.request.HTTPSHandler):
    """urllib's HTTPS handler, with a connection factory that reports each socket to the request's deadline."""

    _context: ssl.SSLContext  # set by HTTPSHandler.__init__

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        factory = _connection_factory(http.client.HTTPSConnection, _deadline_of(req))
        return self.do_open(factory, req, context=self._context)


class _HTTPHandler(urllib.request.HTTPHandler):
    """urllib's plain HTTP handler (loopback mode only), with the same connection factory."""

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_connection_factory(http.client.HTTPConnection, _deadline_of(req)), req)


class UrllibTransport:
    """The default transport.

    `opener` is a test seam: any object with `open(request, timeout=...)`. An injected opener brings its own TLS
    settings and its own deadline: the per-attempt timer covers only the transport's own opener, and an injected
    one gets `timeout_s` as its `timeout` argument and nothing more.
    """

    def __init__(self, *, allow_loopback: bool = False, opener: _Opener | None = None) -> None:
        self._allow_loopback = allow_loopback
        self._own_opener = opener is None
        self._context = _tls_context()
        self._opener: _Opener = opener if opener is not None else self._build_opener()

    def __repr__(self) -> str:
        return f"UrllibTransport(allow_loopback={self._allow_loopback})"

    def _build_opener(self) -> urllib.request.OpenerDirector:
        # No HTTPRedirectHandler and no default handler list: a 3xx is an error response, never followed.
        opener = urllib.request.OpenerDirector()
        opener.addheaders = []
        if not self._allow_loopback:
            opener.add_handler(urllib.request.ProxyHandler())
        # An explicit level 0: on 3.12 a handler built without one copies http.client's process-wide level, and
        # level 1 prints every request, Authorization header included, to stdout.
        opener.add_handler(_HTTPSHandler(debuglevel=0, context=self._context))
        if self._allow_loopback:
            opener.add_handler(_HTTPHandler(debuglevel=0))
        opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
        opener.add_handler(urllib.request.HTTPErrorProcessor())
        return opener

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout_s: float,
    ) -> HttpResponse:
        problem = _request_problem(method, url, headers, body, timeout_s, self._allow_loopback)
        if problem is not None:
            del headers  # the frame that raises holds no header value
            raise ValueError(problem)
        started = time.monotonic()
        deadline = _Deadline() if self._own_opener else None
        timer: threading.Timer | None = None
        try:
            req = self._build(method, url, headers, body)
            if deadline is not None:
                setattr(req, _DEADLINE_ATTR, deadline)
                armed = threading.Timer(timeout_s, deadline.fire)
                armed.name = "jevlin-deadline"
                armed.daemon = True
                armed.start()
                timer = armed
            return self._exchange(req, timeout_s, started, deadline, body_cap(method, url))
        except Exception:
            # anything else (building the request, an exception urllib or http.client did not expect): the
            # exception, and any header text in its args, ends here
            return self._failed("timeout" if _late(deadline) else "request failed", started)
        finally:
            if timer is not None:
                timer.cancel()
                timer.join()
            if deadline is not None:
                deadline.stop()

    @staticmethod
    def _build(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> urllib.request.Request:
        req = urllib.request.Request(url, data=body, method=method)
        agent = USER_AGENT
        for name, value in headers.items():
            lower = name.lower()
            if lower == "user-agent":
                if value and not value.lower().startswith("python-urllib"):
                    agent = value
            elif lower == "authorization":
                req.add_unredirected_header(name, value)
            else:
                req.add_header(name, value)
        req.add_unredirected_header("User-Agent", agent)
        return req

    def _exchange(
        self, req: urllib.request.Request, timeout_s: float, started: float, deadline: _Deadline | None, cap: int
    ) -> HttpResponse:
        """Open, read, close. A failure while the deadline has fired is a timeout, whatever it looks like."""
        try:
            with contextlib.closing(self._opener.open(req, timeout=timeout_s)) as resp:
                status = int(resp.status)
                data: bytes = resp.read(cap + 1)
                if _late(deadline) and not _read_in_full(resp):  # the timer fired and the body may be cut short
                    return self._failed("timeout", started)
                if len(data) <= cap and _short_of_its_length(resp):
                    # the connection ended before the Content-Length was met: not the server's whole answer (an
                    # oversized body keeps its own outcome, checked in _sized)
                    return self._failed("request failed", started)
                headers = _filter_headers(resp.headers.items())
        except urllib.error.HTTPError as e:
            return self._from_http_error(e, started, deadline)
        except urllib.error.URLError as e:
            reason = e.reason
            if _late(deadline) or isinstance(reason, TimeoutError):
                return self._failed("timeout", started)
            if isinstance(reason, ssl.SSLError):
                return self._failed("tls failed", started)
            return self._failed("connection failed", started)
        except TimeoutError:
            return self._failed("timeout", started)
        except ssl.SSLError:
            return self._failed("timeout" if _late(deadline) else "tls failed", started)
        except (OSError, http.client.HTTPException):
            return self._failed("timeout" if _late(deadline) else "connection failed", started)
        except Exception:
            return self._failed("timeout" if _late(deadline) else "request failed", started)
        return self._sized(status, data, headers, started, cap)

    def _failed(self, error: str, started: float) -> HttpResponse:
        return HttpResponse(status=None, seconds=time.monotonic() - started, error=error)

    def _from_http_error(self, e: urllib.error.HTTPError, started: float, deadline: _Deadline | None) -> HttpResponse:
        """An HTTP error status is a normal response. One whose body cannot be read, or is cut short, keeps its
        status with what was read (`b""` if nothing): the status alone decides what the client does, so a 401
        stays an AuthError, and a 429 or 5xx was not served, so its bounded retry is safe. (The request and a
        success body are handled more strictly: a failure there is never a response.)"""
        with contextlib.closing(e):
            status = int(e.code)
            try:
                data: bytes = e.read(MAX_BODY_BYTES + 1)
            except Exception:
                data = b""  # the status alone decides what the client does
            if _late(deadline) and not _read_in_full(e.fp):
                return self._failed("timeout", started)
            headers = _filter_headers(e.headers.items()) if e.headers is not None else {}
        return self._sized(status, data, headers, started, MAX_BODY_BYTES)

    @staticmethod
    def _sized(status: int, data: bytes, headers: dict[str, str], started: float, cap: int) -> HttpResponse:
        """The response, or, past `cap`, its status with no body and `error="body too large"` (it
        arrived and may be charged: the status is kept for the call record)."""
        seconds = time.monotonic() - started
        if len(data) > cap:
            return HttpResponse(status=status, headers=headers, seconds=seconds, error="body too large")
        return HttpResponse(status=status, body=data, headers=headers, seconds=seconds)
