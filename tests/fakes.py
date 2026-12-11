"""Fakes and fixtures. Everything here is generated from placeholders: no real result or page text."""
import contextlib
import email.message
import http.client
import io
import json
import logging
import os
import re
import socket
import threading
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from unittest import mock

from jevlin import Client, CallRecord, HttpResponse, RetryPolicy, Secret
from tests import local_socketpair

SENTINEL = "sr-SENTINELKEY-0f3a9c51d2"
BASE_URL = "https://api.jevlin.ai"
CUTOFF = "2026-03-01T00:00:00Z"
PARTS = (SENTINEL, SENTINEL[:8], SENTINEL[-4:])


def has_part(text: str) -> bool:
    """True if the sentinel, its first 8 or its last 4 characters occur (object addresses are removed first)."""
    cleaned = re.sub(r"0x[0-9a-fA-F]+", "", text)
    return any(p in cleaned for p in PARTS)


def ok(obj: Mapping[str, object], headers: Mapping[str, str] | None = None) -> HttpResponse:
    return HttpResponse(status=200, body=json.dumps(obj).encode(), seconds=0.01, headers=dict(headers or {}))


def status(code: int, headers: Mapping[str, str] | None = None, err: str = "synthetic_error") -> HttpResponse:
    body = json.dumps({"error": "synthetic", "code": err}).encode()
    return HttpResponse(status=code, body=body, seconds=0.01, headers=dict(headers or {}))


def no_response(error: str = "timeout") -> HttpResponse:
    return HttpResponse(status=None, error=error)


def citation(
    url: str = "https://example.com/a",
    published: str | None = None,
    evidence: str | None = None,
) -> dict[str, object]:
    c: dict[str, object] = {"url": url, "title": "Example title 1", "snippet": "Example snippet."}
    if published is not None:
        c["published"] = published
    if evidence is not None:
        c["date_evidence"] = evidence
    return c


def candidate(
    citations: list[dict[str, object]] | None = None, provider: str = "perplexity-search"
) -> dict[str, object]:
    return {
        "provider": provider,
        "kind": "retrieval",
        "tier": "core",
        "status": "ok",
        "citations": citations if citations is not None else [citation()],
    }


def merged_entry(
    url: str = "https://example.com/a",
    published: str | None = None,
    evidence: str | None = None,
) -> dict[str, object]:
    m: dict[str, object] = {
        "url": url,
        "canonical_url": url,
        "source_id": "s_" + "0" * 32,
        "title": "Example title 1",
        "excerpts": ["Example snippet."],
    }
    if published is not None:
        m["published"] = published
    if evidence is not None:
        m["date_evidence"] = evidence
    return m


def search_body(
    as_of: str | None = CUTOFF,
    candidates: list[dict[str, object]] | None = None,
    merged: list[dict[str, object]] | None = None,
    cost: int | None = 5000,
    cache_hit: bool = False,
    request_id: str = "req-0001",
    source: str | None = None,
) -> dict[str, object]:
    """`source` is `filters_applied.as_of.source`: "key" on a pinned run key's search sent without as_of,
    absent otherwise."""
    body: dict[str, object] = {
        "request_id": request_id,
        "query": "example query",
        "chosen": -1,
        "candidates": candidates if candidates is not None else [candidate()],
        "decision": {"providers": ["perplexity-search"]},
        "usage": {"cost_micros": cost, "latency_ms": 120, "cache_hit": cache_hit},
    }
    if as_of is not None:
        body["as_of"] = as_of
        counts: dict[str, object] = {
            "cutoff": as_of,
            "dropped": 0,
            "published_before": 1,
            "same_day": 0,
            "undated": 0,
        }
        if source is not None:
            counts["source"] = source
        body["filters_applied"] = {"as_of": counts}
    if merged is not None:
        body["merged"] = merged
    return body


def fetch_body(
    as_of: str | None = CUTOFF,
    pages: list[dict[str, object]] | None = None,
    request_id: str = "req-fetch-0001",
) -> dict[str, object]:
    body: dict[str, object] = {
        "request_id": request_id,
        "pages": pages
        if pages is not None
        else [
            {
                "source_id": "s_" + "0" * 32,
                "url": "https://example.com/a",
                "title": "Example title 1",
                "status": "ok",
                "content": "Example text.",
                "offset": 0,
                "next_offset": None,
                "content_length": 13,
                "provider": "perplexity",
                "cost_micros": 2000,
            }
        ],
        "usage": {"cost_micros": 2000, "latency_ms": 200},
    }
    if as_of is not None:
        body["as_of"] = as_of
    return body


@dataclass
class Call:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None
    timeout_s: float

    def json(self) -> dict[str, Any]:
        assert self.body is not None
        parsed: dict[str, Any] = json.loads(self.body)
        return parsed


Scripted = HttpResponse | Exception | Callable[[Call], HttpResponse]


class FakeTransport:
    """Answers from a queue and records each call. Never opens a socket."""

    def __init__(self, *responses: Scripted) -> None:
        self.queue: list[Scripted] = list(responses)
        self.calls: list[Call] = []

    def request(
        self, method: str, url: str, *, headers: Mapping[str, str], body: bytes | None, timeout_s: float
    ) -> HttpResponse:
        call = Call(method, url, dict(headers), body, timeout_s)
        self.calls.append(call)
        if not self.queue:
            raise AssertionError("FakeTransport has no scripted response left")
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, HttpResponse):
            return item
        return item(call)


class RecorderLimiter:
    """Logs slot enter and exit; `depth` is 1 inside a slot."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.depth = 0

    @contextlib.contextmanager
    def slot(self, bucket: str) -> Iterator[None]:
        self.events.append(f"enter:{bucket}")
        self.depth += 1
        try:
            yield
        finally:
            self.depth -= 1
            self.events.append(f"exit:{bucket}")


class FakeSleep:
    """A recorder for `sleep`. If given a limiter, it fails when called inside a slot."""

    def __init__(self, limiter: RecorderLimiter | None = None) -> None:
        self.calls: list[float] = []
        self.limiter = limiter

    def __call__(self, seconds: float) -> None:
        if self.limiter is not None:
            assert self.limiter.depth == 0, "slept inside a limiter slot"
        self.calls.append(seconds)


class RecorderGate:
    def __init__(self, fail_before: Exception | None = None) -> None:
        self.before_kinds: list[str] = []
        self.records: list[CallRecord] = []
        self.fail_before = fail_before

    def before(self, kind: str) -> None:
        self.before_kinds.append(kind)
        if self.fail_before is not None:
            raise self.fail_before

    def after(self, record: CallRecord) -> None:
        self.records.append(record)


def make_client(
    transport: FakeTransport,
    sleep: FakeSleep | None = None,
    retry: RetryPolicy | None = None,
    **kwargs: Any,
) -> Client:
    return Client(
        BASE_URL,
        Secret(SENTINEL),
        transport=transport,
        sleep=sleep if sleep is not None else FakeSleep(),
        retry=retry,
        **kwargs,
    )


class LogCapture(logging.Handler):
    """Collects every record on the root logger at DEBUG while active."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def text(self) -> str:
        parts: list[str] = []
        for r in self.records:
            parts.append(r.getMessage())
            parts.append(repr(r.args))
            parts.append(str(r.exc_info))
        return "\n".join(parts)

    @contextlib.contextmanager
    def active(self) -> Iterator["LogCapture"]:
        root = logging.getLogger()
        old = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(self)
        try:
            yield self
        finally:
            root.removeHandler(self)
            root.setLevel(old)


class FakeResponse:
    """What an opener's `open` returns: status, headers, a readable body, close()."""

    def __init__(self, status: int = 200, body: bytes = b"{}", headers: Mapping[str, str] | None = None) -> None:
        self.status = status
        self.headers = email.message.Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v
        self._body = io.BytesIO(body)
        self.closed = False

    def read(self, n: int = -1) -> bytes:
        return self._body.read(n)

    def close(self) -> None:
        self.closed = True


class FakeOpener:
    """An opener double: records each Request, answers in turn from scripted responses or exceptions."""

    def __init__(self, *items: FakeResponse | BaseException) -> None:
        self.items: list[FakeResponse | BaseException] = list(items)
        self.requests: list[urllib.request.Request] = []
        self.timeouts: list[float] = []

    def open(self, fullurl: urllib.request.Request, /, *, timeout: float) -> FakeResponse:
        self.requests.append(fullurl)
        self.timeouts.append(timeout)
        if not self.items:
            raise AssertionError("FakeOpener has no scripted answer left")
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def json_response(obj: Mapping[str, object], status: int = 200, headers: Mapping[str, str] | None = None) -> FakeResponse:
    return FakeResponse(status, json.dumps(obj).encode(), headers)


# ---------------------------------------------------------------------------------------------- a local wire
# The real opener over a local socket pair (`local_socketpair`): nothing leaves the machine, the tripwire stays on for
# every other caller, and the server is a thread in this process.

Serve = Callable[[socket.socket, threading.Event], None]


class PairEnd(socket.socket):
    """The client end of a local socket pair. http.client sets TCP_NODELAY on each new connection, which an AF_UNIX
    socket (the pair on POSIX) refuses; this end takes it as a no-op."""

    def setsockopt(self, *args: Any, **kwargs: Any) -> None:
        return None


@contextlib.contextmanager
def wire(serve: Serve) -> Iterator[PairEnd]:
    """Yields the client end of a socketpair; `serve(server_end, stop)` plays the server in a thread. On exit the
    server is told to stop, both ends are closed and the thread is joined."""
    raw, server = local_socketpair()
    client = PairEnd(raw.family, raw.type, raw.proto, fileno=raw.detach())
    stop = threading.Event()

    def run() -> None:
        try:
            serve(server, stop)
        except OSError:
            pass

    thread = threading.Thread(target=run, name="fake-server", daemon=True)
    thread.start()
    try:
        yield client
    finally:
        stop.set()
        with contextlib.suppress(OSError):
            server.shutdown(socket.SHUT_RDWR)
        thread.join(5)
        server.close()
        client.close()


def read_request(sock: socket.socket) -> bytes:
    """Read until the end of the request's headers (the body, if any, may stay unread)."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
    return data


def answer(body: bytes, *, drip_s: float = 0.0, status_line: bytes = b"HTTP/1.1 200 OK") -> Serve:
    """A server that reads the request and answers `body` as JSON, at once or one byte every `drip_s`."""

    def serve(sock: socket.socket, stop: threading.Event) -> None:
        read_request(sock)
        head = status_line + b"\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body)
        sock.sendall(head)
        if not drip_s:
            sock.sendall(body)
            return
        for i in range(len(body)):
            if stop.wait(drip_s):
                return
            sock.sendall(body[i : i + 1])

    return serve


def connect_to(end: socket.socket) -> Callable[[http.client.HTTPConnection], None]:
    """A replacement for `HTTPSConnection.connect` that skips TCP and TLS and uses `end` as the connection."""

    def connect(self: http.client.HTTPConnection) -> None:
        end.settimeout(self.timeout)
        self.sock = end

    return connect


@contextlib.contextmanager
def no_proxy() -> Iterator[None]:
    """The environment for a wire test: whatever proxy is set, the default transport goes direct. Build the
    transport inside it (ProxyHandler reads the environment when it is built)."""
    with mock.patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}):
        yield
