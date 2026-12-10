"""The key is never exposed: not in reprs, logs, exceptions, files, the environment or debug output."""
import contextlib
import copy
import http.client
import io
import json
import os
import pickle
import ssl
import tempfile
import traceback
import unittest
import urllib.error
from collections.abc import Callable
from io import BytesIO
from unittest import mock

from jevlin import (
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


if __name__ == "__main__":
    unittest.main()
