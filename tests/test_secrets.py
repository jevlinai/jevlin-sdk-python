"""The key is never exposed: not in reprs, logs, exceptions, files, the environment, debug output or the tool
layer's observations."""
import asyncio
import contextlib
import copy
import http.client
import io
import json
import os
import pickle
import re
import ssl
import tempfile
import time
import traceback
import tracemalloc
import unittest
import urllib.error
from collections.abc import Callable, Iterator, Mapping
from io import BytesIO
from typing import Any
from unittest import mock

import jevlin.tools as tools
from jevlin import (
    AsyncClient,
    AuthError,
    Client,
    DatedGuard,
    HttpResponse,
    JevlinError,
    RateLimited,
    RateLimitExhausted,
    RequestRefused,
    RetryAfterTooLong,
    RetryPolicy,
    Secret,
    ServerError,
    SnapshotGuardError,
    TransportError,
    UnexpectedResponse,
    UrllibTransport,
)
from tests.fakes import (
    BASE_URL,
    CUTOFF,
    SENTINEL,
    FakeOpener,
    FakeResponse,
    FakeSleep,
    FakeTransport,
    LogCapture,
    RecorderGate,
    answer,
    candidate,
    citation,
    connect_to,
    fetch_body,
    has_part,
    json_response,
    make_client,
    no_proxy,
    no_response,
    ok,
    search_body,
    status,
    wire,
)
from jevlin.client import MIN_SCRUBBED_KEY_LENGTH
from jevlin.tools import AnswerKeyGuard, AsyncToolSet, ToolSet
from tests.tool_fixtures import entry, fetch_reply, page, search_reply

class RedactionTests(unittest.TestCase):
    def test_the_client_and_secret_show_no_part_of_the_key(self) -> None:
        secret = Secret(SENTINEL)
        client = Client("https://api.jevlin.ai", secret, transport=UrllibTransport(opener=FakeOpener()))
        for name, text in (
            ("repr(client)", repr(client)),
            ("str(client)", str(client)),
            ("repr(transport)", repr(client.transport)),
            ("repr(secret)", repr(secret)),
            ("str(secret)", str(secret)),
            ("f-string", f"{secret}"),
            ("percent", "%s" % secret),
            ("format", format(secret)),
            ("vars(client)", json.dumps(vars(client), default=repr)),
        ):
            with self.subTest(name):
                self.assertFalse(has_part(text), name)
        self.assertEqual(repr(secret), "Secret(<redacted>)")
        self.assertIn("<redacted>", repr(client))

    def test_a_secret_cannot_be_pickled_copied_or_inspected(self) -> None:
        secret = Secret(SENTINEL)
        calls: list[tuple[str, Callable[[], object]]] = [
            ("pickle", lambda: pickle.dumps(secret)),
            ("pickle protocol 0", lambda: pickle.dumps(secret, protocol=0)),
            ("copy", lambda: copy.copy(secret)),
            ("deepcopy", lambda: copy.deepcopy(secret)),
            ("reduce", lambda: secret.__reduce__()),
            ("getstate", lambda: secret.__getstate__()),
            ("vars", lambda: vars(secret)),
        ]
        for name, call in calls:
            with self.subTest(name):
                with self.assertRaises(TypeError):
                    call()
        self.assertFalse(hasattr(secret, "__dict__"))

    def test_a_secret_compares_by_identity_not_value(self) -> None:
        self.assertNotEqual(Secret(SENTINEL), Secret(SENTINEL))
        self.assertNotEqual(hash(Secret(SENTINEL)), hash(SENTINEL))

    def test_a_string_is_not_a_key(self) -> None:
        with self.assertRaises(ValueError) as cm:
            Client("https://api.jevlin.ai", SENTINEL)  # type: ignore[arg-type]
        self.assertFalse(has_part(str(cm.exception)))


class LogTests(unittest.TestCase):
    def test_debug_logging_never_holds_the_key(self) -> None:
        capture = LogCapture()
        transport = FakeTransport(
            ok(search_body()),
            ok(fetch_body()),
            status(429, {"Retry-After": "5"}),
            ok(search_body(as_of=None)),
        )
        client = make_client(transport, FakeSleep())
        with capture.active():
            client.search("example query", as_of=CUTOFF)
            client.fetch(["https://example.com/a"], as_of=CUTOFF)
            client.search("example query")
        self.assertGreaterEqual(len(capture.records), 4)
        self.assertFalse(has_part(capture.text()))
        self.assertTrue(all(r.name == "jevlin" for r in capture.records))
        self.assertTrue(any("wait_s" in r.getMessage() for r in capture.records))


def search_with(
    transport: FakeTransport | UrllibTransport,
    *,
    as_of: str | None = None,
    guard: DatedGuard | None = None,
    retry: RetryPolicy | None = None,
) -> object:
    client = Client("https://api.jevlin.ai", Secret(SENTINEL), transport=transport, sleep=FakeSleep(), retry=retry)
    return client.search("example query", as_of=as_of, guard=guard)


def failure_of(
    transport: FakeTransport | UrllibTransport,
    *,
    as_of: str | None = None,
    guard: DatedGuard | None = None,
    retry: RetryPolicy | None = None,
) -> BaseException:
    try:
        search_with(transport, as_of=as_of, guard=guard, retry=retry)
    except BaseException as e:  # noqa: BLE001
        return e
    raise AssertionError("expected an exception")


def redirect_response(code: int, text: str) -> HttpResponse:
    return HttpResponse(status=code, body=text.encode(), headers={"location": "https://example.org/" + text})


class ExceptionTests(unittest.TestCase):
    def check(self, exc: BaseException) -> None:
        texts = [str(exc), repr(exc), repr(exc.args), "".join(traceback.format_exception(exc))]
        for text in texts:
            self.assertFalse(has_part(text), type(exc).__name__)

    def test_error_responses_whose_bodies_carry_the_key(self) -> None:
        leaked = json.dumps({"error": f"bad {SENTINEL}", "code": "invalid_request", "message": SENTINEL}).encode()
        for code in (400, 401, 402, 403, 404, 500, 502):
            with self.subTest(code=code):
                transport = FakeTransport(HttpResponse(status=code, body=leaked), HttpResponse(status=code, body=leaked))
                exc = failure_of(transport)
                self.assertIsInstance(exc, JevlinError)
                self.check(exc)

    def test_rate_limit_errors(self) -> None:
        self.check(failure_of(FakeTransport(status(429, {"Retry-After": "301"}))))
        self.check(failure_of(FakeTransport(*[status(429, {"Retry-After": "300"})] * 3)))
        exhausted = FakeTransport(status(429, {"Retry-After": "5"}), status(429, {"Retry-After": "5"}))
        self.check(failure_of(exhausted, retry=RetryPolicy(max_total_wait_s=5)))

    def test_transport_errors_from_the_real_transport_do_not_copy_exception_text(self) -> None:
        def http_error() -> urllib.error.HTTPError:
            return urllib.error.HTTPError(
                "https://api.jevlin.ai/x", 500, SENTINEL, http.client.HTTPMessage(), BytesIO(SENTINEL.encode())
            )

        makers: list[Callable[[], BaseException]] = [
            lambda: TimeoutError(SENTINEL),
            lambda: urllib.error.URLError(SENTINEL),
            lambda: ssl.SSLError(SENTINEL),
            lambda: ConnectionResetError(SENTINEL),
            http_error,
        ]
        for make in makers:
            with self.subTest(err=type(make()).__name__):
                transport = UrllibTransport(opener=FakeOpener(make(), make()))
                self.check(failure_of(transport))

    def test_guard_refusals_and_unexpected_responses(self) -> None:
        body = search_body(candidates=[candidate([citation(url="https://example.com/" + SENTINEL, published="2026-03-09")])])
        self.check(failure_of(FakeTransport(ok(body)), as_of=CUTOFF))
        self.check(failure_of(FakeTransport(HttpResponse(status=200, body=SENTINEL.encode()))))
        self.check(failure_of(FakeTransport(redirect_response(302, SENTINEL))))
        self.check(failure_of(FakeTransport(no_response())))
        bad = search_body(as_of=None, candidates=[candidate([citation(evidence=SENTINEL)])])
        self.check(failure_of(FakeTransport(ok(bad))))
        self.check(failure_of(FakeTransport(ok(search_body())), as_of="2026-04-01T00:00:00Z", guard=DatedGuard(CUTOFF)))

    def test_a_well_shaped_echo_of_the_key_is_not_kept_as_request_id_or_code(self) -> None:
        # An echo that fits the request-id alphabet (or a key that fits the code alphabet)
        code_key = "sr_SENTINELKEY_0f3a9c51d2"  # a key whose characters are all allowed in a code
        for status_code in (401, 200):
            cases: list[tuple[str, HttpResponse, str]] = [
                ("header", HttpResponse(status=status_code, body=b"{}", headers={"X-Request-Id": SENTINEL}), SENTINEL),
                ("body id", HttpResponse(status=status_code, body=json.dumps({"request_id": SENTINEL}).encode()), SENTINEL),
                ("body id inside", HttpResponse(status=status_code, body=json.dumps({"request_id": "x" + SENTINEL + "y"}).encode()), SENTINEL),
                ("code", HttpResponse(status=status_code, body=json.dumps({"code": code_key, "request_id": code_key}).encode()), code_key),
            ]
            for name, resp, key in cases:
                with self.subTest(status=status_code, where=name):
                    if status_code == 200:
                        body = search_body(as_of=None)
                        del body["request_id"]
                        body.update(json.loads(resp.body))
                        resp = HttpResponse(status=200, body=json.dumps(body).encode(), headers=resp.headers)
                    gate = RecorderGate()
                    client = Client(BASE_URL, Secret(key), transport=FakeTransport(resp), gate=gate, sleep=FakeSleep())
                    if status_code == 401:
                        with self.assertRaises(AuthError) as cm:
                            client.search("q")
                        exc = cm.exception
                        self.assertIsNone(exc.request_id)
                        self.assertIsNone(exc.code)
                        texts = [str(exc), repr(exc)]
                    else:
                        # the result's request_id is dropped; its raw body is the response as received
                        result = client.search("q")
                        self.assertIsNone(result.request_id)
                        texts = [repr(result.request_id)]
                    self.assertEqual([r.request_id for r in gate.records], [None])
                    texts.append(repr(gate.records))
                    for text in texts:
                        self.assertNotIn(key, text)
        # an echo in the body does not hide a good header id
        resp = HttpResponse(status=401, body=json.dumps({"request_id": SENTINEL}).encode(), headers={"X-Request-Id": "req-1"})
        with self.assertRaises(AuthError) as cm:
            make_client(FakeTransport(resp)).search("q")
        self.assertEqual(cm.exception.request_id, "req-1")

    def test_a_key_in_the_error_body_is_not_the_request_id_or_code(self) -> None:
        body = json.dumps({"code": SENTINEL + " x", "request_id": SENTINEL + " x"}).encode()
        exc = failure_of(FakeTransport(HttpResponse(status=400, body=body)))
        assert isinstance(exc, JevlinError)
        self.assertIsNone(exc.code)
        self.assertIsNone(exc.request_id)


def raised(call: Callable[[], object]) -> BaseException:
    try:
        call()
    except BaseException as e:  # noqa: BLE001
        return e
    raise AssertionError("expected an exception")


def rendered_with_locals(exc: BaseException) -> str:
    """The traceback as `traceback` renders it with every frame's locals, the context and cause chain included."""
    return "".join(traceback.TracebackException(type(exc), exc, exc.__traceback__, capture_locals=True).format())


def auth_headers() -> dict[str, str]:
    return {"Authorization": "Bearer " + SENTINEL, "Accept": "application/json"}


def real_transport(*items: BaseException | FakeResponse) -> UrllibTransport:
    return UrllibTransport(opener=FakeOpener(*items))


def http_error(code: int, body: bytes = b"{}") -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://api.jevlin.ai/v1/search", code, "x", http.client.HTTPMessage(), BytesIO(body))


class FrameLocalsTests(unittest.TestCase):
    """No frame of a raised error, nor of its context or cause, holds the key. The responses here do not
    echo the key, so it could reach a frame only through the client or the transport. The failure helpers keep
    the key out of the test's own frames (it is built inline, never bound to a name)."""

    def check(self, exc: BaseException, kind: type[BaseException], marker: str) -> None:
        self.assertIsInstance(exc, kind)
        text = rendered_with_locals(exc)
        self.assertIn(marker, text)  # the locals really were rendered
        self.assertFalse(has_part(text), type(exc).__name__)

    def test_every_client_error_path(self) -> None:
        dated = search_body(candidates=[candidate([citation(published="2026-03-09")])])
        odd_evidence = search_body(as_of=None, candidates=[candidate([citation(evidence="not_a_kind")])])
        paths: list[tuple[str, Callable[[], object], type[BaseException]]] = [
            ("400", lambda: search_with(FakeTransport(status(400))), RequestRefused),
            ("401", lambda: search_with(FakeTransport(status(401))), AuthError),
            ("402", lambda: search_with(FakeTransport(status(402))), AuthError),
            ("403", lambda: search_with(FakeTransport(status(403))), AuthError),
            ("404", lambda: search_with(FakeTransport(status(404))), RequestRefused),
            ("5xx twice", lambda: search_with(FakeTransport(status(500), status(502))), ServerError),
            ("Retry-After too long", lambda: search_with(FakeTransport(status(429, {"Retry-After": "301"}))), RetryAfterTooLong),
            (
                "wait exhausted",
                lambda: search_with(
                    FakeTransport(status(429, {"Retry-After": "5"}), status(429, {"Retry-After": "5"})),
                    retry=RetryPolicy(max_total_wait_s=5),
                ),
                RateLimitExhausted,
            ),
            (
                "429 not retried",
                lambda: make_client(FakeTransport(status(429)))._send(
                    "POST", "/v1/search", {"query": "q"}, retry_statuses=frozenset()
                ),
                RateLimited,
            ),
            ("no response", lambda: search_with(FakeTransport(no_response())), TransportError),
            ("guard: response", lambda: search_with(FakeTransport(ok(dated)), as_of=CUTOFF), SnapshotGuardError),
            (
                "guard: request",
                lambda: search_with(FakeTransport(ok(search_body())), as_of="2026-04-01T00:00:00Z", guard=DatedGuard(CUTOFF)),
                SnapshotGuardError,
            ),
            ("not JSON", lambda: search_with(FakeTransport(HttpResponse(status=200, body=b"not json"))), UnexpectedResponse),
            ("redirect", lambda: search_with(FakeTransport(HttpResponse(status=302))), UnexpectedResponse),
            ("odd evidence", lambda: search_with(FakeTransport(ok(odd_evidence))), UnexpectedResponse),
            (
                "body cap",
                lambda: search_with(FakeTransport(HttpResponse(status=200, error="body too large"))),
                UnexpectedResponse,
            ),
        ]
        for name, call, kind in paths:
            with self.subTest(name):
                self.check(raised(call), kind, "self = Client(base_url=")

    def test_every_real_transport_error_path(self) -> None:
        paths: list[tuple[str, Callable[[], UrllibTransport], type[BaseException]]] = [
            ("timeout", lambda: real_transport(TimeoutError("x")), TransportError),
            ("url error", lambda: real_transport(urllib.error.URLError("x")), TransportError),
            ("tls", lambda: real_transport(ssl.SSLError("x")), TransportError),
            ("reset", lambda: real_transport(ConnectionResetError("x")), TransportError),
            (
                "encode error",
                lambda: real_transport(UnicodeEncodeError("latin-1", "Bearer " + SENTINEL, 7, 8, "x")),
                TransportError,
            ),
            ("http 500 twice", lambda: real_transport(http_error(500), http_error(500)), ServerError),
            ("http 401", lambda: real_transport(http_error(401)), AuthError),
            ("body cap", lambda: real_transport(FakeResponse(200, b"x" * (9 * 1024 * 1024))), UnexpectedResponse),
        ]
        for name, make, kind in paths:
            with self.subTest(name):
                self.check(raised(lambda: search_with(make())), kind, "self = Client(base_url=")

    def test_a_key_passed_to_the_client_as_a_str(self) -> None:
        # the misuse the README warns about: the ValueError's frames hold no part of the key
        exc = raised(lambda: Client("https://api.jevlin.ai", SENTINEL))  # type: ignore[arg-type]
        self.check(exc, ValueError, "base_url = ")

    def test_the_transports_own_value_errors(self) -> None:
        url = "https://api.jevlin.ai/v1/search"
        t = UrllibTransport(opener=FakeOpener())
        paths: list[tuple[str, Callable[[], object]]] = [
            ("method", lambda: t.request("PUT", url, headers=auth_headers(), body=None, timeout_s=1.0)),
            ("url", lambda: t.request("POST", "http://example.com/", headers=auth_headers(), body=None, timeout_s=1.0)),
            ("header name", lambda: t.request("POST", url, headers={**auth_headers(), "X A": "1"}, body=None, timeout_s=1.0)),
            ("header value", lambda: t.request("POST", url, headers={**auth_headers(), "X-A": "\u2019"}, body=None, timeout_s=1.0)),
            ("body", lambda: t.request("POST", url, headers=auth_headers(), body="x", timeout_s=1.0)),  # type: ignore[arg-type]
            ("timeout", lambda: t.request("POST", url, headers=auth_headers(), body=None, timeout_s=0)),
        ]
        for name, call in paths:
            with self.subTest(name):
                self.check(raised(call), ValueError, "method = ")


HANDLE = "rh_" + "0123456789abcdef" * 2
END_LINE: dict[str, object] = {"kind": "end", "rollouts": 0, "next_cursor": ""}
ROLLOUT_CALLS: dict[str, Callable[[Client], object]] = {
    "put_outcome": lambda c: c.rollouts.put_outcome(
        question_id="q", rollout_id="r", answer=1, outcome=1, rollout_handle=HANDLE, tool_id="t"
    ),
    "delete_outcomes": lambda c: c.rollouts.delete_outcomes(group_id="g"),
    "summary": lambda c: c.rollouts.summary(run_key="k1"),
    "export": lambda c: c.rollouts.export(),
    "create_managed": lambda c: c.rollouts.create_managed(
        question_id="q", rollout_id="r", arm="a", as_of=CUTOFF, max_searches=1, max_reads=1
    ),
    "delete_managed": lambda c: c.rollouts.delete_managed(HANDLE),
}


def echoed_success(name: str, key: str) -> HttpResponse:
    headers = {"x-request-id": key}
    body: dict[str, object] = {"request_id": key, "question_id": key, "rollout_handle": key, "later": [key], key: key}
    if name == "summary":
        body = {**body, "totals": {"note": key}, "run": {"key": {"id": key}, "ledger": {"note": key}}}
    if name == "export":
        lines = [{"kind": "rollout", "answer": key, key: key}, {**END_LINE, "next_cursor": key}]
        return HttpResponse(status=200, body=b"\n".join(json.dumps(x).encode() for x in lines), headers=headers)
    code = {"create_managed": 201, "delete_managed": 204}.get(name, 200)
    return HttpResponse(status=code, body=b"" if code == 204 else json.dumps(body).encode(), headers=headers)


class RolloutRouteKeyTests(unittest.TestCase):
    def test_an_echoed_key_is_in_no_result_and_no_log(self) -> None:
        for name, call in ROLLOUT_CALLS.items():
            client = make_client(FakeTransport(echoed_success(name, SENTINEL)))
            with self.subTest(name), LogCapture().active() as logs:
                result = call(client)
                for text in (repr(result), repr(getattr(result, "raw", None)), repr(client.rollouts), logs.text()):
                    self.assertFalse(has_part(text), text)

    def test_an_echoed_key_is_in_no_error_and_no_log(self) -> None:
        body = ('{"error":"%s","code":"%s","request_id":"%s"}' % (SENTINEL, SENTINEL, SENTINEL)).encode()
        for name, call in ROLLOUT_CALLS.items():
            for code in (400, 403, 500):
                answer_ = HttpResponse(status=code, body=body, headers={"x-request-id": SENTINEL})
                client = make_client(FakeTransport(answer_, answer_))
                with self.subTest(name, code=code), LogCapture().active() as logs:
                    exc = raised(lambda: call(client))
                    for text in (str(exc), repr(exc), repr(vars(exc)), "".join(traceback.format_exception(exc)), logs.text()):
                        self.assertFalse(has_part(text), text)

    def test_no_frame_of_an_error_holds_the_key(self) -> None:
        # the answers do not echo the key, so it could reach a frame only through the client
        for name, call in ROLLOUT_CALLS.items():
            paths: list[tuple[str, Callable[[], FakeTransport], type[BaseException]]] = [
                ("400", lambda: FakeTransport(status(400)), RequestRefused),
                ("5xx twice", lambda: FakeTransport(status(500), status(502)), ServerError),
                ("no response", lambda: FakeTransport(no_response()), TransportError),
                ("unexpected status", lambda: FakeTransport(HttpResponse(status=299, body=b"{}")), UnexpectedResponse),
            ]
            for path, transport, kind in paths:
                with self.subTest(name, path=path):
                    exc = raised(lambda: call(make_client(transport())))
                    self.assertIsInstance(exc, kind)
                    text = rendered_with_locals(exc)
                    self.assertIn("self = Client(base_url=", text)
                    self.assertFalse(has_part(text))
        cut = raised(lambda: ROLLOUT_CALLS["export"](make_client(FakeTransport(HttpResponse(status=200, body=b"")))))
        self.assertIsInstance(cut, UnexpectedResponse)
        self.assertFalse(has_part(rendered_with_locals(cut)))


class WhereTheKeyGoesTests(unittest.TestCase):
    def test_one_authorization_header_reaches_the_transport_and_nothing_else_holds_it(self) -> None:
        transport = FakeTransport(ok(search_body(as_of=None)))
        make_client(transport).search("example query")
        call = transport.calls[0]
        self.assertEqual(call.headers["Authorization"], "Bearer " + SENTINEL)
        for name, value in call.headers.items():
            if name != "Authorization":
                self.assertNotIn(SENTINEL, value)
        self.assertNotIn(SENTINEL, call.url)
        self.assertNotIn(SENTINEL, (call.body or b"").decode())
        self.assertNotIn(SENTINEL, repr(call.json()))

    def test_the_real_transport_uses_an_unredirected_header(self) -> None:
        opener = FakeOpener(json_response(search_body(as_of=None)))
        client = Client("https://api.jevlin.ai", Secret(SENTINEL), transport=UrllibTransport(opener=opener))
        client.search("example query")
        req = opener.requests[0]
        self.assertEqual(req.unredirected_hdrs["Authorization"], "Bearer " + SENTINEL)
        self.assertNotIn("Authorization", req.headers)
        self.assertNotIn(SENTINEL, repr(req.headers) + req.full_url + repr(req.data) + repr(req.get_method()))


class DebugOutputTests(unittest.TestCase):
    def test_stdout_and_stderr_hold_no_key_and_debuglevel_is_untouched(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        before = http.client.HTTPConnection.debuglevel
        opener = FakeOpener(json_response(search_body(as_of=None)), FakeResponse(500))
        client = Client("https://api.jevlin.ai", Secret(SENTINEL), transport=UrllibTransport(opener=opener))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            client.search("example query")
            transport = UrllibTransport(opener=FakeOpener(FakeResponse(500)))
            transport.request("GET", "https://api.jevlin.ai/healthz", headers={"Authorization": "Bearer " + SENTINEL}, body=None, timeout_s=1.0)
        self.assertFalse(has_part(out.getvalue() + err.getvalue()))
        self.assertEqual(http.client.HTTPConnection.debuglevel, before)
        handler = [h for h in getattr(UrllibTransport()._opener, "handlers") if hasattr(h, "_debuglevel")]
        self.assertTrue(handler)
        self.assertTrue(all(getattr(h, "_debuglevel") == 0 for h in handler))


class ProcessWideDebugLevelTests(unittest.TestCase):
    """On 3.12 a handler built without an explicit level copies http.client's process-wide one, and level 1
    prints each request, Authorization included, to stdout. The request here runs through the real opener."""

    def setUp(self) -> None:
        before = (http.client.HTTPConnection.debuglevel, http.client.HTTPSConnection.debuglevel)

        def restore() -> None:
            http.client.HTTPConnection.debuglevel, http.client.HTTPSConnection.debuglevel = before

        self.addCleanup(restore)
        http.client.HTTPConnection.debuglevel = 1
        http.client.HTTPSConnection.debuglevel = 1

    def test_every_handler_is_built_at_level_zero(self) -> None:
        for loopback in (False, True):
            with self.subTest(loopback=loopback):
                handlers = [h for h in getattr(UrllibTransport(allow_loopback=loopback)._opener, "handlers") if hasattr(h, "_debuglevel")]
                self.assertEqual(len(handlers), 2 if loopback else 1)
                self.assertEqual([getattr(h, "_debuglevel") for h in handlers], [0] * len(handlers))

    def test_a_real_request_prints_nothing(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        body = json.dumps(search_body(as_of=None)).encode()
        with no_proxy(), wire(answer(body)) as end, mock.patch.object(http.client.HTTPSConnection, "connect", connect_to(end)):
            client = Client("https://api.jevlin.ai", Secret(SENTINEL))
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                result = client.search("example query")
        self.assertEqual(result.request_id, "req-0001")  # the real opener ran end to end
        self.assertEqual(out.getvalue() + err.getvalue(), "")


class FilesAndEnvironmentTests(unittest.TestCase):
    def test_no_file_and_no_environment_variable_holds_the_key_after_a_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old = os.getcwd()
            os.chdir(tmp)
            try:
                make_client(FakeTransport(ok(search_body()), status(401))).search("example query", as_of=CUTOFF)
                with self.assertRaises(JevlinError):
                    make_client(FakeTransport(status(401))).search("example query")
            finally:
                os.chdir(old)
            self.assertEqual(os.listdir(tmp), [])
        self.assertFalse(any(SENTINEL in v for v in os.environ.values()))



# ---------------------------------------------------------------------------------------------- the tool layer
# Every assertion below that compares text holding a copy of the key says only `assertTrue`/`assertFalse` with a fixed
# message, so that a failure prints no copy.

KEY_LETTERS = re.sub(r"[^a-z0-9]", "", SENTINEL.lower())  # what a copy holds, in order
PAGE = "https://example.com/"
A = PAGE + "a"


def letters(text: str) -> str:
    """The ASCII letters and digits of `text`, lowercased, once every `<redacted>` is taken out (so that a key split
    around one would still show)."""
    return re.sub(r"[^a-z0-9]", "", text.replace("<redacted>", "").lower())


def mixed_case(text: str) -> str:
    return "".join(c.upper() if i % 2 else c.lower() for i, c in enumerate(text))


def key_with(count: int) -> str:
    """The shortest start of the sentinel with `count` ASCII letters and digits."""
    return next(SENTINEL[:n] for n in range(len(SENTINEL) + 1) if len(letters(SENTINEL[:n])) == count)


# (name, the copy as a page holds it, what an observation shows in its place, whether it fits in a URL to read)
COPIES: list[tuple[str, str, str, bool]] = [
    ("exact", SENTINEL, "<redacted>", True),
    ("upper case", SENTINEL.upper(), "<redacted>", True),
    ("mixed case", mixed_case(SENTINEL), "<redacted>", True),
    ("split by dashes", "-".join(SENTINEL), "<redacted>", True),
    ("split by spaces", " ".join(SENTINEL), "<redacted>", False),
    ("split by dots", ".".join(SENTINEL), "<redacted>", True),
    ("split by line ends", SENTINEL[:7] + "\n" + SENTINEL[7:15] + "\r\n" + SENTINEL[15:], "<redacted>", False),
    # tags with no letter or digit in them; `<b>` holds a letter, which breaks a copy (see NEAR_MISSES)
    ("split by tags", SENTINEL[:6] + "<!-- -->" + SENTINEL[6:12] + "</>" + SENTINEL[12:], "<redacted>", False),
    ("wrapped in punctuation", "[(" + SENTINEL.upper() + ")]", "[(<redacted>)]", True),
    ("twice", SENTINEL.upper() + " and " + "-".join(mixed_case(SENTINEL)), "<redacted> and <redacted>", False),
]

# (name, text that is not a copy and stays as it is)
NEAR_MISSES: list[tuple[str, str]] = [
    ("one character changed", SENTINEL[:11] + "Q" + SENTINEL[12:]),
    ("the first half", SENTINEL[: len(SENTINEL) // 2]),
    ("a letter between two key characters", SENTINEL[:12] + "x" + SENTINEL[12:]),
    ("split by <b>, whose b is a letter", SENTINEL[:6] + "<b>" + SENTINEL[6:]),
]


def search_hit(text: str) -> dict[str, object]:
    hit = entry(PAGE + text, title="Example " + text + " title")
    hit["excerpts"] = ["Example snippet " + text + "."]
    return hit


def read_page(text: str) -> dict[str, object]:
    return page(content="Example text " + text + " more text.", title="Example " + text + " title")


def search_fields(text: str) -> dict[str, str]:
    """A search result's fields from `search_hit(text)`, with the copy shown as `text`."""
    return {"title": "Example " + text + " title", "url": PAGE + text, "snippet": "Example snippet " + text + "."}


def read_fields(text: str, url: str | None) -> dict[str, str]:
    """A read's fields from `read_page(text)`, with the copy shown as `text`; `url`, if given, the URL shown."""
    fields = {"title": "Example " + text + " title", "text": "Example text " + text + " more text."}
    if url is not None:
        fields["url"] = url
    return fields


def tool_observations(
    hits: list[dict[str, object]], fetched: dict[str, object], read_url: str, key: str = SENTINEL, **kwargs: Any
) -> Iterator[tuple[str, Mapping[str, object], Mapping[str, object]]]:
    """One search answered with `hits` and one read of `read_url` answered with `fetched`, by a `ToolSet` and by an
    `AsyncToolSet` on a client with `key`: (which, the search's observation, the read's)."""

    def answers() -> FakeTransport:
        return FakeTransport(search_reply(CUTOFF, *hits), fetch_reply(CUTOFF, fetched))

    sync = ToolSet(Client(BASE_URL, Secret(key), transport=answers(), sleep=FakeSleep()), as_of=CUTOFF, **kwargs)
    yield "ToolSet", sync.search("q"), sync.read(read_url)
    tool_set = AsyncToolSet(
        AsyncClient(BASE_URL, Secret(key), transport=answers(), sleep=FakeSleep()), as_of=CUTOFF, **kwargs
    )

    async def both() -> tuple[Mapping[str, object], Mapping[str, object]]:
        return await tool_set.search("q"), await tool_set.read(read_url)

    searched, read = asyncio.run(both())
    yield "AsyncToolSet", searched, read


def read_by_both(
    answers: list[HttpResponse], read_url: str, **kwargs: Any
) -> Iterator[tuple[str, Mapping[str, object]]]:
    """One read of `read_url`, answered with `answers`, by a `ToolSet` and by an `AsyncToolSet`."""
    sync = ToolSet(make_client(FakeTransport(*answers)), as_of=CUTOFF, **kwargs)
    yield "ToolSet", sync.read(read_url)
    client = AsyncClient(BASE_URL, Secret(SENTINEL), transport=FakeTransport(*answers), sleep=FakeSleep())
    yield "AsyncToolSet", asyncio.run(AsyncToolSet(client, as_of=CUTOFF, **kwargs).read(read_url))


def read_text(fetched: dict[str, object], read_url: str = A, key: str = SENTINEL, **kwargs: Any) -> str:
    """The text of one `ToolSet` read answered with `fetched`."""
    transport = FakeTransport(fetch_reply(CUTOFF, fetched))
    obs = ToolSet(Client(BASE_URL, Secret(key), transport=transport, sleep=FakeSleep()), as_of=CUTOFF, **kwargs).read(read_url)
    text = obs["text"]
    assert isinstance(text, str)
    return text


def only_result(obs: Mapping[str, object]) -> Mapping[str, object]:
    results = obs["results"]
    assert isinstance(results, list) and len(results) == 1
    result = results[0]
    assert isinstance(result, dict)
    return result


def adversarial(size: int) -> str:
    """`size` characters that hold no copy of the sentinel but keep a scan busy: prefixes of it that miss only its
    last character, with long runs of other characters between theirs, without any, and around `<redacted>`; runs
    of other characters alone; and its first two letters repeated (the scan's fallbacks). It ends with a letter the
    key does not hold, so no part of a copy is cut at its end."""
    near = SENTINEL[:-1]
    sections = (
        "".join(c + "-._ /" * 12 for c in near) + "z ",
        "-._ /\n" * 2000,
        (near.upper() + " ") * 40,
        "<redacted>".join(near) + "z ",
        "sr" * 1000 + " ",
    )
    text = "".join(sections)
    text = (text * (size // len(text) + 1))[: size - 2] + "z."
    assert len(text) == size and KEY_LETTERS not in letters(text)
    return text


def nested(depth: int) -> str:
    """A copy inside a copy, `depth` times: each level is the sentinel split around the level inside it."""
    text = SENTINEL.upper()
    for level in range(depth):
        cut = 4 + level % 15
        text = SENTINEL[:cut] + text + SENTINEL[cut:]
    return text


class ToolObservationKeyTests(unittest.TestCase):
    """A search result's title, URL and snippet, and a read's title, text and URL, show `<redacted>` for every copy of
    the client's key: its ASCII letters and digits in order, in any case, with only other characters between them."""

    def check_fields(self, where: str, obs: Mapping[str, object], fields: Mapping[str, str]) -> None:
        for field, want in fields.items():
            self.assertTrue(obs[field] == want, f"{where}: {field}")

    def check_no_copy(self, where: str, *observations: Mapping[str, object]) -> None:
        def strings(value: object) -> Iterator[str]:
            if isinstance(value, str):
                yield value
            elif isinstance(value, Mapping):
                for k, v in value.items():
                    yield from strings(k)
                    yield from strings(v)
            elif isinstance(value, list):
                for v in value:
                    yield from strings(v)

        for obs in observations:
            for text in strings(obs):
                self.assertFalse(KEY_LETTERS in letters(text), where)
                self.assertFalse(has_part(text), where)

    def test_every_copy_becomes_redacted_in_every_field(self) -> None:
        for name, copy_, shown, fits_url in COPIES:
            read_url = PAGE + copy_ if fits_url else A
            seen = list(tool_observations([search_hit(copy_)], read_page(copy_), read_url))
            for which, searched, read in seen:
                with self.subTest(copy=name, tools=which):
                    result = only_result(searched)
                    self.assertEqual(sorted(result), ["date", "ref", "snippet", "title", "url"])
                    self.assertEqual(sorted(read), ["read_id", "ref", "status", "text", "title", "url"])
                    self.assertEqual((searched["status"], read["status"]), ("ok", "ok"))
                    self.check_fields(name, result, search_fields(shown))
                    self.check_fields(name, read, read_fields(shown, PAGE + shown if fits_url else A))
                    self.check_no_copy(name, searched, read)
            # the same observations, byte for byte, from both tool sets
            self.assertTrue(seen[0][1:] == seen[1][1:], name)

    def test_near_misses_stay(self) -> None:
        for name, text in NEAR_MISSES:
            self.assertFalse(KEY_LETTERS in letters(text), name)
            for which, searched, read in tool_observations([search_hit(text)], read_page(text), PAGE + text):
                with self.subTest(near_miss=name, tools=which):
                    self.check_fields(name, only_result(searched), search_fields(text))
                    self.check_fields(name, read, read_fields(text, PAGE + text))
                    self.assertFalse("<redacted>" in json.dumps([searched, read]), name)

    def test_a_key_under_the_minimum_length_is_not_looked_for(self) -> None:
        self.assertEqual(MIN_SCRUBBED_KEY_LENGTH, 16)
        for count in (MIN_SCRUBBED_KEY_LENGTH - 1, MIN_SCRUBBED_KEY_LENGTH):
            key = key_with(count)
            copy_ = key.upper()  # not the exact key, which the client's own scrub would replace
            shown = copy_ if count < MIN_SCRUBBED_KEY_LENGTH else "<redacted>"
            hits = [search_hit(copy_)]
            for which, searched, read in tool_observations(hits, read_page(copy_), PAGE + copy_, key=key):
                with self.subTest(letters_and_digits=count, tools=which):
                    self.check_fields(f"{count}", only_result(searched), search_fields(shown))
                    self.check_fields(f"{count}", read, read_fields(shown, PAGE + shown))
            with self.subTest(letters_and_digits=count, where="the end of a read's text"):
                end = read_text(page(content="Example text " + copy_[:-2]), key=key)
                self.assertTrue(end == "Example text " + (copy_[:-2] if shown == copy_ else shown), f"{count}")

    def test_a_copy_across_the_read_chars_cut_is_redacted_before_the_cut(self) -> None:
        start = "Example text "
        whole = start + "<redacted> more text."
        copy_ = SENTINEL.upper()
        for read_chars in range(len(start) + 1, len(start) + len(copy_) + 1):
            with self.subTest(read_chars=read_chars):
                text = read_text(page(content=start + copy_ + " more text."), read_chars=read_chars)
                self.assertTrue(text == whole[:read_chars], f"cut at {read_chars}")
                self.assertFalse(has_part(text) or KEY_LETTERS[: tools._CUT_PART_MIN] in letters(text), f"{read_chars}")

    def test_a_read_text_that_ends_inside_a_copy_loses_that_part(self) -> None:
        # the service cuts a page's text at the characters the request asks for, which may fall inside a copy
        copy_ = SENTINEL.upper()
        for end in range(1, len(copy_)):
            part = copy_[:end]
            held = len(letters(part))
            with self.subTest(letters_and_digits=held, characters=end):
                text = read_text(page(content="Example text " + part, title="Example " + part))
                if held >= tools._CUT_PART_MIN:
                    after = part[len(part.rstrip("-")) :]  # the characters after the part's last key character stay
                    self.assertTrue(text == "Example text <redacted>" + after, f"{end}")
                else:
                    self.assertTrue(text == "Example text " + part, f"{end}")
        self.assertTrue(read_text(page(content="Example text " + copy_[:9] + " -")) == "Example text <redacted> -")
        # longer than the characters asked for: cut there first, as the service would have
        longer = "x" * 1990 + copy_
        self.assertTrue(read_text(page(content=longer), read_chars=1000) == "x" * 1000)
        self.assertTrue(read_text(page(content="y" * 995 + copy_), read_chars=1000) == "y" * 995 + "<reda")

    def test_overlapping_and_nested_copies(self) -> None:
        key = tools._key_letters(Client(BASE_URL, Secret(SENTINEL), transport=FakeTransport()))
        self.assertTrue(key == KEY_LETTERS)
        # copies sharing characters (a key that starts and ends alike) become one <redacted>
        bordered = "abcabcab" * 2
        self.assertEqual(tools._fallbacks(bordered)[-1], 8)
        self.assertEqual(tools._redact_key("a " + bordered[:12] + " b", bordered), "a " + bordered[:12] + " b")
        self.assertEqual(tools._redact_key("a " + bordered + "-" + bordered[8:] + " b", bordered), "a <redacted> b")
        self.assertEqual(tools._redact_key("x " + "ab" * 10 + " y", "ab" * 8), "x <redacted> y")
        self.assertEqual(tools._redact_key("x " + "ab" * 8 + "." + "ab" * 8 + " y", "ab" * 8), "x <redacted> y")
        self.assertEqual(tools._redact_key("x " + "ab" * 8 + " z " + "ab" * 8, "ab" * 8), "x <redacted> z <redacted>")
        # a copy split around a copy of itself, already redacted or not
        around = SENTINEL[:9] + "<redacted>" + SENTINEL[9:]
        self.assertTrue(tools._redact_key("Example " + around + " text.", key) == "Example <redacted> text.")
        self.assertTrue(tools._redact_key("Example " + nested(2) + " text.", key) == "Example <redacted> text.")
        # deeper than the reads allow: the whole text
        self.assertEqual(tools._KEY_ROUNDS, 4)
        self.assertTrue(tools._redact_key("Example " + nested(3) + " text.", key) == "<redacted>")
        self.assertTrue(read_text(page(content="Example " + nested(3) + " text.")) == "<redacted>")

    def test_no_frame_of_an_error_raised_while_building_an_observation_holds_the_key(self) -> None:
        # the key's letters stay inside the redaction's own frames, which have returned by then
        searched = FakeTransport(search_reply(CUTOFF, search_hit("example")))
        read = FakeTransport(fetch_reply(CUTOFF, read_page("example")))
        paths: list[tuple[str, str, Callable[[], object]]] = [
            ("search", "_day", lambda: ToolSet(make_client(searched), as_of=CUTOFF).search("q")),
            ("read", "after_cutoff", lambda: ToolSet(make_client(read), as_of=CUTOFF).read(A)),
        ]
        for name, step, call in paths:
            with self.subTest(name):
                with mock.patch.object(tools, step, side_effect=RuntimeError("stopped")):
                    exc = raised(call)
                self.assertIsInstance(exc, RuntimeError)
                text = rendered_with_locals(exc)
                self.assertIn("self = ToolSet(", text)  # the locals really were rendered
                self.assertFalse(has_part(text) or KEY_LETTERS in letters(text), name)

    def test_every_read_observation_shows_the_url_asked_for_redacted(self) -> None:
        guard_here = AnswerKeyGuard(rules=[("example.com", "")])  # the URL asked for: refused before it is sent
        guard_there = AnswerKeyGuard(rules=[("example.org", "")])  # the page the read led to: withheld
        rows: list[tuple[str, list[HttpResponse], dict[str, Any], str, str | None]] = [
            ("ok", [fetch_reply(CUTOFF, page())], {}, "ok", None),
            ("failed", [fetch_reply(CUTOFF, page(status="failed", content=None, reason="Some-Reason"))], {}, "error",
             "read failed: somereason"),
            ("transport error", [no_response(), no_response()], {}, "error", "transport error"),
            ("refused", [status(400)], {}, "error", "http 400"),
            ("unreadable", [fetch_reply(CUTOFF, page(), page())], {}, "error", "unreadable response"),
            ("refused by the guard before sending", [], {"guard": guard_here}, "error", "source excluded"),
            ("excluded after a redirect", [fetch_reply(CUTOFF, page(page_url="https://example.org/b"))],
             {"guard": guard_there}, "error", "source excluded"),
            ("withheld as published after the cutoff", [fetch_reply(CUTOFF, {**page(), "published": "2026-03-01T13:00:00Z"})],
             {}, "no_content", None),
        ]
        for copy_name, copy_ in (("upper case", SENTINEL.upper()), ("split by dashes", "-".join(SENTINEL))):
            for name, answers, kwargs, want_status, want_error in rows:
                for which, obs in read_by_both(answers, PAGE + copy_, **kwargs):
                    with self.subTest(copy=copy_name, read=name, tools=which):
                        self.assertEqual((obs["status"], obs.get("error")), (want_status, want_error))
                        self.assertTrue(obs["url"] == PAGE + "<redacted>", name)
                        self.check_no_copy(name, obs)

    def test_the_scan_keeps_memory_bounded_by_the_key(self) -> None:
        text = "ab" * 100_000  # key characters that never make a copy: each one is read
        tracemalloc.start()
        try:
            out = tools._redact_key(text, KEY_LETTERS)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertIs(out, text)
        self.assertLess(peak, 1_000_000)  # one index per character read would be several megabytes

    def test_a_read_text_is_cut_to_the_characters_asked_for_before_the_scan(self) -> None:
        real = tools._redact_key
        for read_chars, asked in ((10, 1000), (1000, 1000), (1500, 1500)):
            seen: list[int] = []

            def spy(text: str, key: str, *, cut: bool = False) -> str:
                seen.append(len(text))  # the length only: never the text or the key
                return real(text, key, cut=cut)

            content = "x" * (asked + 500) + SENTINEL.upper()
            with self.subTest(read_chars=read_chars), mock.patch.object(tools, "_redact_key", spy):
                text = read_text(page(content=content), read_chars=read_chars)
                self.assertIn(asked, seen)  # the text, cut to what was asked for
                self.assertEqual(max(seen), asked)
                self.assertTrue(text == "x" * read_chars, f"{read_chars}")

    def test_every_character_is_read_as_the_failure_reason_check_reads_it(self) -> None:
        # `_server_word` lowercases its text, then keeps ASCII letters and digits. Lowercasing a text differs from
        # lowercasing each character only for a final sigma, whose two forms are both outside ASCII.
        differ = [
            cp
            for cp in range(0x110000)
            if tools._NOT_ALNUM.sub("", chr(cp).lower()) != tools._KEY_CHARS.get(chr(cp), "")
        ]
        self.assertEqual(differ, [])
        self.assertEqual(sorted(c for c in tools._KEY_CHARS if not c.isascii()), ["\u0130", "\u212a"])
        # so a copy written with either is a copy for both
        client = make_client(FakeTransport())
        for name, copy_ in (
            ("KELVIN SIGN", SENTINEL.replace("K", "\u212a")),
            ("LATIN CAPITAL LETTER I WITH DOT ABOVE", SENTINEL.upper().replace("I", "\u0130")),
        ):
            self.assertEqual(tools._server_word(client, "x " + copy_), "unknown")
            for which, searched, read in tool_observations([search_hit(copy_)], read_page(copy_), A):
                with self.subTest(copy=name, tools=which):
                    self.check_fields(name, only_result(searched), search_fields("<redacted>"))
                    self.check_fields(name, read, read_fields("<redacted>", A))

    def test_an_adversarial_text_of_read_chars_takes_well_under_a_second(self) -> None:
        size = tools._READ_CHARS_LIMIT
        self.assertEqual(size, 50_000)
        texts = {"near misses": adversarial(size), "nested copies": ("Example " + nested(4000))[:size]}
        self.assertEqual([len(t) for t in texts.values()], [size, size])
        for name, text in texts.items():
            with self.subTest(name):
                began = time.perf_counter()
                shown = read_text(page(content=text), read_chars=size)
                elapsed = time.perf_counter() - began
                self.assertTrue(shown == (text if name == "near misses" else "<redacted>"), name)
                self.assertLess(elapsed, 1.0)


if __name__ == "__main__":
    unittest.main()
