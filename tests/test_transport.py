"""The urllib transport, with a fake opener and no socket."""
import http.client
import inspect
import json
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable
from io import BytesIO
from typing import Any
from unittest import mock

from jevlin import Client, HttpResponse, Secret, TransportError, UnexpectedResponse, UrllibTransport, __version__
from tests import local_socketpair
from jevlin.transport import MAX_BODY_BYTES, MAX_EXPORT_BYTES, _Deadline, _stdlib_verify_flags, body_cap
from tests.fakes import (
    SENTINEL,
    FakeOpener,
    FakeResponse,
    FakeSleep,
    RecorderGate,
    answer,
    connect_to,
    fetch_body,
    json_response,
    Serve,
    no_proxy,
    read_request,
    search_body,
    wire,
)

UA = f"jevlin-python/{__version__}"
BAD_TEXT = "LEAKED-EXCEPTION-TEXT"


def transport_with(opener: FakeOpener, *, allow_loopback: bool = False) -> UrllibTransport:
    return UrllibTransport(allow_loopback=allow_loopback, opener=opener)


def do(t: UrllibTransport, method: str = "GET", url: str = "https://api.jevlin.ai/healthz", **kw: Any) -> Any:
    return t.request(
        method, url, headers=kw.pop("headers", {}), body=kw.pop("body", None), timeout_s=kw.pop("timeout_s", 5.0)
    )


class UserAgentTests(unittest.TestCase):
    def test_every_route_carries_the_package_user_agent(self) -> None:
        opener = FakeOpener(
            json_response(search_body(as_of=None)),
            json_response(fetch_body(as_of=None)),
            json_response({"ok": True}),
            json_response({"ok": True}),
            json_response({"ok": True}),
        )
        t = transport_with(opener)
        client = Client("https://api.jevlin.ai", Secret(SENTINEL), transport=t)
        client.search("example query")
        client.fetch(["https://example.com/a"])
        do(t, "GET")  # /healthz, no headers of the caller's own
        do(t, "GET", headers={"Accept": "application/json"})
        do(t, "DELETE", url="https://api.jevlin.ai/v1/example/1")
        self.assertEqual(len(opener.requests), 5)
        for req in opener.requests:
            with self.subTest(url=req.full_url.rsplit("/", 1)[-1], method=req.get_method()):
                self.assertEqual(req.get_header("User-agent"), UA)
                self.assertFalse(str(req.get_header("User-agent")).startswith("Python-urllib"))

    def test_a_callers_urllib_default_is_replaced_and_a_custom_one_kept(self) -> None:
        opener = FakeOpener(FakeResponse(), FakeResponse())
        t = transport_with(opener)
        do(t, headers={"User-Agent": "Python-urllib/3.12"})
        do(t, headers={"user-agent": "my-trainer/1"})
        self.assertEqual(opener.requests[0].get_header("User-agent"), UA)
        self.assertEqual(opener.requests[1].get_header("User-agent"), "my-trainer/1")

    def test_the_package_never_sends_urllibs_own_default(self) -> None:
        self.assertEqual(getattr(UrllibTransport()._opener, "addheaders"), [])


class RedirectTests(unittest.TestCase):
    def test_the_opener_has_no_redirect_handler(self) -> None:
        handlers = getattr(UrllibTransport()._opener, "handlers")
        self.assertFalse(any(isinstance(h, urllib.request.HTTPRedirectHandler) for h in handlers))
        self.assertFalse(any(isinstance(h, urllib.request.HTTPHandler) for h in handlers))
        self.assertTrue(any(isinstance(h, urllib.request.HTTPSHandler) for h in handlers))

    def test_loopback_adds_the_plain_handler_and_no_proxy_handler(self) -> None:
        handlers = getattr(UrllibTransport(allow_loopback=True)._opener, "handlers")
        self.assertTrue(any(isinstance(h, urllib.request.HTTPHandler) for h in handlers))
        self.assertFalse(any(isinstance(h, urllib.request.HTTPRedirectHandler) for h in handlers))
        self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) for h in handlers))
        # the default opener keeps the proxy handler: HTTPS_PROXY, NO_PROXY and the system settings apply. Proxy
        # discovery is set here, not taken from the machine: with no proxy at all, urllib drops the handler
        with mock.patch("urllib.request.getproxies", return_value={"https": "http://127.0.0.1:3128"}):
            handlers = getattr(UrllibTransport()._opener, "handlers")
            self.assertTrue(any(isinstance(h, urllib.request.ProxyHandler) for h in handlers))
            handlers = getattr(UrllibTransport(allow_loopback=True)._opener, "handlers")
            self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) for h in handlers))

    def test_every_redirect_is_one_request_and_an_unexpected_response(self) -> None:
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                opener = FakeOpener(FakeResponse(code, b"", {"Location": "https://example.org/elsewhere"}))
                client = Client("https://api.jevlin.ai", Secret(SENTINEL), transport=transport_with(opener))
                with self.assertRaises(UnexpectedResponse) as cm:
                    client.search("example query")
                self.assertEqual(cm.exception.status, code)
                self.assertEqual(len(opener.requests), 1)
                self.assertNotIn("example.org", str(cm.exception))

    def test_a_redirect_delivered_as_an_http_error_is_not_followed_either(self) -> None:
        err = urllib.error.HTTPError("https://api.jevlin.ai/v1/search", 302, "x", http.client.HTTPMessage(), BytesIO(b""))
        opener = FakeOpener(err)
        client = Client("https://api.jevlin.ai", Secret(SENTINEL), transport=transport_with(opener))
        with self.assertRaises(UnexpectedResponse):
            client.search("example query")
        self.assertEqual(len(opener.requests), 1)


class HttpsOnlyTests(unittest.TestCase):
    def refused(self, url: str, **kw: Any) -> None:
        opener = FakeOpener(FakeResponse())
        with self.assertRaises(ValueError) as cm:
            do(transport_with(opener, **kw), url=url)
        self.assertEqual(opener.requests, [])
        if url:
            self.assertNotIn(url, str(cm.exception))

    def test_other_schemes_and_userinfo_are_refused_before_the_opener(self) -> None:
        for url in (
            "http://example.com",
            "ftp://example.com",
            "file:///etc/passwd",
            "//example.com",
            "https" + "://u:p" + "@example.com/",
            "https://",
            "https://example.com/a b",
            "",
        ):
            with self.subTest(url=url):
                self.refused(url)
                self.refused(url, allow_loopback=True)

    def test_loopback_only_when_asked_and_only_exactly(self) -> None:
        for url in ("http://127.0.0.1:1234", "http://localhost:1234"):
            with self.subTest(url=url):
                self.refused(url)
                opener = FakeOpener(FakeResponse())
                do(transport_with(opener, allow_loopback=True), url=url)
                self.assertEqual(len(opener.requests), 1)
        for host in ("127.0.0.1.example.com", "localhost.example.com", "127.0.0.2", "0.0.0.0"):
            with self.subTest(host=host):
                self.refused("http://" + host + ":1234", allow_loopback=True)
        self.refused("http://127.0.0.1", allow_loopback=True)  # no port
        self.refused("http://127.0.0.1:0", allow_loopback=True)

    def test_unsupported_methods_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            do(transport_with(FakeOpener()), "PUT")


class TlsTests(unittest.TestCase):
    def test_the_context_verifies_certificates_and_host_names(self) -> None:
        t = UrllibTransport()
        ctx = t._context
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertIs(ctx.check_hostname, True)
        handlers = getattr(t._opener, "handlers")
        https = [h for h in handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(len(https), 1)
        self.assertIs(getattr(https[0], "_context"), ctx)
        self.assertEqual(getattr(https[0], "_debuglevel"), 0)

    def test_sslkeylogfile_is_neither_opened_nor_created(self) -> None:
        # create_default_context opened SSLKEYLOGFILE, and a directory there made the constructor raise
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "tls-keys.log")
            with mock.patch.dict(os.environ, {"SSLKEYLOGFILE": tmp}):
                with self.assertRaises(OSError):
                    ssl.create_default_context()  # the variable is live
            for value in (tmp, missing):
                with self.subTest(value=os.path.basename(value)):
                    with mock.patch.dict(os.environ, {"SSLKEYLOGFILE": value}):
                        t = UrllibTransport()
                        Client("https://api.jevlin.ai", Secret(SENTINEL))
                    self.assertIsNone(t._context.keylog_filename)
                    https = [h for h in getattr(t._opener, "handlers") if isinstance(h, urllib.request.HTTPSHandler)]
                    self.assertIsNone(getattr(https[0], "_context").keylog_filename)
            self.assertEqual(os.listdir(tmp), [])  # nothing created

    def test_the_context_matches_the_stdlib_default_on_this_python(self) -> None:
        # On 3.13 create_default_context adds VERIFY_X509_PARTIAL_CHAIN | VERIFY_X509_STRICT
        env = {k: v for k, v in os.environ.items() if k != "SSLKEYLOGFILE"}
        with mock.patch.dict(os.environ, env, clear=True):
            ours, stdlib = UrllibTransport()._context, ssl.create_default_context()
        for name in ("verify_flags", "verify_mode", "check_hostname", "minimum_version", "maximum_version", "options", "protocol"):
            with self.subTest(name):
                self.assertEqual(getattr(ours, name), getattr(stdlib, name))

    def test_the_verify_flags_follow_the_python_version(self) -> None:
        strict = ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
        self.assertEqual(_stdlib_verify_flags((3, 11)), ssl.VerifyFlags(0))
        self.assertEqual(_stdlib_verify_flags((3, 12)), ssl.VerifyFlags(0))
        self.assertEqual(_stdlib_verify_flags((3, 13)), strict)
        self.assertEqual(_stdlib_verify_flags((3, 14)), strict)
        self.assertEqual(_stdlib_verify_flags((4, 0)), strict)

    def test_the_context_takes_the_flags_for_the_running_python(self) -> None:
        # on 3.11 and 3.12 the flags are none, so this checks they are applied at all
        strict = ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
        with mock.patch("jevlin.transport._stdlib_verify_flags", return_value=strict) as flags:
            ctx = UrllibTransport()._context
        flags.assert_called_once_with((sys.version_info[0], sys.version_info[1]))
        self.assertEqual(ctx.verify_flags & strict, strict)

    def test_the_context_loads_the_default_trust_roots(self) -> None:
        with mock.patch.object(ssl.SSLContext, "load_default_certs", autospec=True) as load:
            t = UrllibTransport()
        load.assert_called_once_with(t._context)
        self.assertEqual(t._context.protocol, ssl.PROTOCOL_TLS_CLIENT)

    def test_no_constructor_argument_turns_verification_off(self) -> None:
        self.assertEqual(set(inspect.signature(UrllibTransport).parameters), {"allow_loopback", "opener"})

    def test_http_client_debug_level_is_untouched(self) -> None:
        before = (http.client.HTTPConnection.debuglevel, http.client.HTTPSConnection.debuglevel)
        UrllibTransport()
        self.assertEqual(before, (0, 0))
        self.assertEqual((http.client.HTTPConnection.debuglevel, http.client.HTTPSConnection.debuglevel), before)


class ErrorTests(unittest.TestCase):
    def test_an_http_error_is_a_normal_response(self) -> None:
        hdrs = http.client.HTTPMessage()
        hdrs["Retry-After"] = "7"
        err = urllib.error.HTTPError("https://api.jevlin.ai/x", 404, BAD_TEXT, hdrs, BytesIO(b'{"code": "not_found"}'))
        resp = do(transport_with(FakeOpener(err)))
        self.assertEqual(resp.status, 404)
        self.assertEqual(resp.body, b'{"code": "not_found"}')
        self.assertEqual(resp.headers, {"retry-after": "7"})
        self.assertIsNone(resp.error)

    def test_connection_failures_are_status_none_with_a_fixed_text(self) -> None:
        import socket

        cases: list[tuple[BaseException, str]] = [
            (urllib.error.URLError(BAD_TEXT), "connection failed"),
            (urllib.error.URLError(socket.timeout(BAD_TEXT)), "timeout"),
            (urllib.error.URLError(ssl.SSLError(BAD_TEXT)), "tls failed"),
            (socket.timeout(BAD_TEXT), "timeout"),
            (TimeoutError(BAD_TEXT), "timeout"),
            (ssl.SSLError(BAD_TEXT), "tls failed"),
            (ssl.SSLCertVerificationError(BAD_TEXT), "tls failed"),
            (ConnectionResetError(BAD_TEXT), "connection failed"),
            (http.client.RemoteDisconnected(BAD_TEXT), "connection failed"),
            (http.client.IncompleteRead(b"", 5), "connection failed"),
        ]
        for exc, expected in cases:
            with self.subTest(exc=type(exc).__name__):
                resp = do(transport_with(FakeOpener(exc)))
                self.assertIsNone(resp.status)
                self.assertEqual(resp.error, expected)
                self.assertNotIn(BAD_TEXT, repr(resp))

    def test_any_other_exception_is_request_failed_and_carries_nothing_out(self) -> None:
        # http.client encodes header values in putheader(); a UnicodeEncodeError holds the whole value
        leaky: list[Exception] = [
            UnicodeEncodeError("latin-1", "Bearer " + SENTINEL + "\u2019", 7, 8, "ordinal not in range(256)"),
            ValueError(SENTINEL),
            KeyError(SENTINEL),
            TypeError(SENTINEL),
            AssertionError(SENTINEL),
        ]
        for exc in leaky:
            with self.subTest(exc=type(exc).__name__):
                resp = do(transport_with(FakeOpener(exc)))
                self.assertEqual((resp.status, resp.error), (None, "request failed"))
                self.assertNotIn(SENTINEL, repr(resp))

    def test_a_failure_before_the_opener_is_request_failed_too(self) -> None:
        # building the request and starting the deadline's timer happen outside the opener's own handling
        failures: list[tuple[str, BaseException]] = [
            ("jevlin.transport.threading.Timer", RuntimeError("can't start new thread")),
            ("jevlin.transport.urllib.request.Request", UnicodeEncodeError("ascii", SENTINEL, 0, 1, "no")),
            ("jevlin.transport.urllib.request.Request", KeyError(SENTINEL)),
        ]
        for target, exc in failures:
            with self.subTest(target=target, exc=type(exc).__name__):
                t = UrllibTransport()  # its own opener: the deadline's timer is part of the path
                with mock.patch.object(t._opener, "open") as opener_open, mock.patch(target, side_effect=exc):
                    resp = do(t, "POST", "https://api.jevlin.ai/v1/search", headers={"Authorization": "Bearer " + SENTINEL})
                self.assertEqual((resp.status, resp.error), (None, "request failed"))
                opener_open.assert_not_called()

    def test_the_timeout_reaches_the_opener(self) -> None:
        opener = FakeOpener(FakeResponse())
        do(transport_with(opener))
        self.assertEqual(opener.timeouts, [5.0])

    def test_the_response_is_closed(self) -> None:
        resp = FakeResponse()
        do(transport_with(FakeOpener(resp)))
        self.assertTrue(resp.closed)


class HeaderTests(unittest.TestCase):
    def test_only_exact_names_are_kept(self) -> None:
        resp = FakeResponse(
            headers={
                "X-Not-Retry-After": "1",
                "Retry-After": "5",
                "X-RateLimit-Remaining": "1",
                "X-Request-Id": "a",
                "Content-Type": "x",
                "Set-Cookie": "s=1",
                "X-Other-Request-Id": "b",
                "X-Foo-RateLimit-Limit": "1",
            }
        )
        got = do(transport_with(FakeOpener(resp))).headers
        self.assertEqual(got, {"retry-after": "5", "x-ratelimit-remaining": "1", "x-request-id": "a", "content-type": "x"})

    def test_letter_case_does_not_matter(self) -> None:
        resp = FakeResponse(headers={"RETRY-AFTER": "5", "x-ratelimit-reset": "2", "x-REQUEST-id": "r"})
        got = do(transport_with(FakeOpener(resp))).headers
        self.assertEqual(got, {"retry-after": "5", "x-ratelimit-reset": "2", "x-request-id": "r"})

    def test_a_repeated_retry_after_keeps_the_last(self) -> None:
        resp = FakeResponse()
        resp.headers["Retry-After"] = "5"
        resp.headers["Retry-After"] = "9"
        self.assertEqual(do(transport_with(FakeOpener(resp))).headers, {"retry-after": "9"})

    def test_caller_headers_with_line_breaks_or_nul_are_refused(self) -> None:
        for headers in (
            {"X-A\r\nInjected": "1"},
            {"X-A": "1\r\nInjected: 2"},
            {"X-A": "1\nx"},
            {"X-A": "1\0"},
            {"": "1"},
        ):
            with self.subTest(headers=repr(headers)):
                opener = FakeOpener(FakeResponse())
                with self.assertRaises(ValueError) as cm:
                    do(transport_with(opener), headers=headers)
                self.assertEqual(opener.requests, [])
                self.assertNotIn("Injected", str(cm.exception))

    def test_names_must_be_tokens_and_values_printable_ascii(self) -> None:
        bad: list[dict[Any, Any]] = [
            {"X A": "1"},
            {"X:A": "1"},
            {"X-\u00c4": "1"},
            {"Authorization": "Bearer Injected\u2019"},
            {"Authorization": "Bearer \ufeffInjected"},
            {"X-A": "\u00e9"},
            {"X-A": "1\t2"},
            {"X-A": "\x7f"},
            {"X-A": 1},
            {1: "x"},
        ]
        for headers in bad:
            with self.subTest(headers=ascii(headers)):
                opener = FakeOpener(FakeResponse())
                with self.assertRaises(ValueError) as cm:
                    do(transport_with(opener), headers=headers)
                self.assertEqual(opener.requests, [])
                self.assertNotIn("Injected", str(cm.exception))
        opener = FakeOpener(FakeResponse())
        do(transport_with(opener), headers={"X-Token_ok.1!#$%&'*+^`|~": "printable ascii, spaces too ~"})
        self.assertEqual(len(opener.requests), 1)

    def test_the_body_and_timeout_are_checked_before_the_opener(self) -> None:
        cases: list[tuple[Any, Any]] = [("a str", 5.0), (None, 0), (None, float("nan")), (None, 3601), (None, True)]
        for body, timeout_s in cases:
            with self.subTest(body=body, timeout_s=timeout_s):
                opener = FakeOpener(FakeResponse())
                t = transport_with(opener)
                with self.assertRaises(ValueError):
                    t.request("POST", "https://api.jevlin.ai/v1/search", headers={}, body=body, timeout_s=timeout_s)
                self.assertEqual(opener.requests, [])


class BodyCapTests(unittest.TestCase):
    def test_a_9_mib_body_keeps_its_status_and_is_an_unexpected_response(self) -> None:
        big = FakeResponse(200, b"x" * (9 * 1024 * 1024), {"X-Request-Id": "req-big-1"})
        resp = do(transport_with(FakeOpener(big)))
        self.assertEqual((resp.status, resp.body, resp.error), (200, b"", "body too large"))
        self.assertEqual(resp.headers, {"x-request-id": "req-big-1"})
        # through the client: UnexpectedResponse, and the call record carries the real status (it arrived)
        gate = RecorderGate()
        big = FakeResponse(200, b"x" * (9 * 1024 * 1024), {"X-Request-Id": "req-big-1"})
        client = Client("https://api.jevlin.ai", Secret(SENTINEL), transport=transport_with(FakeOpener(big)), gate=gate)
        with self.assertRaises(UnexpectedResponse) as cm:
            client.search("example query")
        self.assertEqual(cm.exception.status, 200)
        self.assertIn("too large", str(cm.exception))
        self.assertEqual([(r.http_status, r.request_id, r.cost_micros) for r in gate.records], [(200, "req-big-1", None)])

    def test_only_the_rollout_export_reads_past_the_usual_cap(self) -> None:
        export = "https://api.jevlin.ai/v1/rollouts/export"
        self.assertEqual(body_cap("GET", export + "?limit=1&cursor=abc"), MAX_EXPORT_BYTES)
        for method, url in (
            ("POST", export),
            ("GET", "https://api.jevlin.ai/v1/rollouts/summary"),
            ("GET", "https://api.jevlin.ai/v1/rollouts/exports"),
            ("GET", "https://api.jevlin.ai/v1/rollouts/export/r1"),
            ("GET", "https://api.jevlin.ai/v1/traces?before=/v1/rollouts/export"),
            ("POST", "https://api.jevlin.ai/v1/search"),
        ):
            with self.subTest(method=method, url=url):
                self.assertEqual(body_cap(method, url), MAX_BODY_BYTES)
        # one rollout past the usual cap arrives whole, through the client
        line = b'{"kind":"rollout","rollout_id":"r1","text":"' + b"x" * (9 * 1024 * 1024) + b'"}\n{"kind":"end","next_cursor":""}\n'
        opener = FakeOpener(FakeResponse(200, line))
        client = Client("https://api.jevlin.ai", Secret(SENTINEL), transport=transport_with(opener))
        page = client.rollouts.export(rollout_id="r1")
        self.assertEqual([len(str(r["text"])) for r in page.lines], [9 * 1024 * 1024])
        # past its own cap (lowered here) it is refused, not cut
        with mock.patch("jevlin.transport.MAX_EXPORT_BYTES", 1024):
            resp = do(transport_with(FakeOpener(FakeResponse(200, b"x" * 1025))), url=export)
            self.assertEqual((resp.status, resp.body, resp.error), (200, b"", "body too large"))
            resp = do(transport_with(FakeOpener(FakeResponse(200, b"x" * 1024))), url=export)
            self.assertEqual((resp.status, len(resp.body), resp.error), (200, 1024, None))

    def test_a_big_error_body_is_capped_too(self) -> None:
        err = urllib.error.HTTPError("https://api.jevlin.ai/x", 500, "x", http.client.HTTPMessage(), BytesIO(b"x" * (9 * 1024 * 1024)))
        resp = do(transport_with(FakeOpener(err)))
        self.assertEqual((resp.status, resp.body, resp.error), (500, b"", "body too large"))

    def test_a_body_at_the_cap_is_fine(self) -> None:
        resp = do(transport_with(FakeOpener(FakeResponse(200, b"x" * (8 * 1024 * 1024)))))
        self.assertEqual(len(resp.body), 8 * 1024 * 1024)


DRIP_BODY = b'{"request_id":"req-drip-0001"}'  # 30 bytes: 6 s at one byte every 0.2 s


def create_connection_to(end: socket.socket) -> Callable[..., socket.socket]:
    """A replacement for socket.create_connection: the TCP connect is skipped and `end` is the socket."""

    def create_connection(address: Any, timeout: Any = None, *args: Any, **kwargs: Any) -> socket.socket:
        end.settimeout(timeout)
        return end

    return create_connection


def chunked(body: bytes, *, drip_s: float = 0.0) -> Serve:
    """A server that sends `body` as one chunk and the last chunk; with `drip_s`, the chunk one byte at a time."""

    def serve(sock: socket.socket, stop: threading.Event) -> None:
        read_request(sock)
        sock.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + b"%x\r\n" % len(body))
        if drip_s:
            for i in range(len(body)):
                if stop.wait(drip_s):
                    return
                sock.sendall(body[i : i + 1])
        else:
            sock.sendall(body)
        sock.sendall(b"\r\n0\r\n\r\n")
        stop.wait(30)

    return serve


def deadline_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "jevlin-deadline"]


class DeadlineTests(unittest.TestCase):
    """`timeout_s` bounds each attempt from opening the connection to the last body byte. Each test runs the
    real opener over a local socketpair; one byte every 0.2 s never trips the 1 s socket timeout on its own."""

    def timed(self, call: Callable[[], HttpResponse]) -> tuple[HttpResponse, float]:
        t0 = time.monotonic()
        resp = call()
        return resp, time.monotonic() - t0

    def test_a_body_that_trickles_past_the_deadline_is_a_timeout(self) -> None:
        with no_proxy(), wire(answer(DRIP_BODY, drip_s=0.2)) as end, mock.patch.object(
            http.client.HTTPSConnection, "connect", connect_to(end)
        ):
            t = UrllibTransport()
            resp, took = self.timed(lambda: do(t, "POST", "https://api.jevlin.ai/v1/search", timeout_s=1.0))
        self.assertEqual((resp.status, resp.error), (None, "timeout"))
        self.assertLess(took, 2.5)
        self.assertEqual(deadline_threads(), [])

    def test_a_trickle_on_a_loopback_connection_is_cut_too(self) -> None:
        with wire(answer(DRIP_BODY, drip_s=0.2)) as end, mock.patch("socket.create_connection", create_connection_to(end)):
            t = UrllibTransport(allow_loopback=True)
            resp, took = self.timed(lambda: do(t, "POST", "http://127.0.0.1:8080/v1/search", timeout_s=1.0))
        self.assertEqual((resp.status, resp.error), (None, "timeout"))
        self.assertLess(took, 2.5)

    def test_a_proxy_that_trickles_its_connect_reply_is_cut(self) -> None:
        # The CONNECT reply is read line by line inside connect(), before connect() returns: only the socket
        # reported when it is created can be cut there. (A TLS handshake needs no such test: CPython already
        # bounds the whole handshake by the socket timeout.)
        reply = b"HTTP/1.1 200 Connection established\r\n\r\n"
        requests: list[bytes] = []

        def serve(sock: socket.socket, stop: threading.Event) -> None:
            requests.append(read_request(sock))  # the CONNECT request
            for i in range(len(reply)):
                if stop.wait(0.2):
                    return
                sock.sendall(reply[i : i + 1])
            stop.wait(30)  # then no TLS at all

        proxy = {"HTTPS_PROXY": "http://127.0.0.1:3128", "https_proxy": "http://127.0.0.1:3128"}
        with mock.patch.dict(os.environ, proxy), wire(serve) as end:
            for name in ("NO_PROXY", "no_proxy"):
                os.environ.pop(name, None)
            with mock.patch("socket.create_connection", create_connection_to(end)):
                t = UrllibTransport()
                resp, took = self.timed(lambda: do(t, "POST", "https://api.jevlin.ai/v1/search", timeout_s=1.0))
        self.assertEqual((resp.status, resp.error), (None, "timeout"))
        self.assertLess(took, 2.5)
        self.assertTrue(requests[0].startswith(b"CONNECT api.jevlin.ai:443 HTTP/1."), requests[0][:40])  # 3.11: 1.0

    def after_the_timer(self, serve: Serve) -> HttpResponse:
        """The response when the timer fires after the body is in but before the transport looks: the read
        returns the whole body, then waits for the timer."""
        fired = threading.Event()
        real_fire = _Deadline.fire
        real_read = http.client.HTTPResponse.read

        def fire(deadline: _Deadline) -> None:
            real_fire(deadline)
            fired.set()

        def read(resp: http.client.HTTPResponse, amt: int | None = None) -> bytes:
            data = real_read(resp, amt)
            fired.wait(5.0)
            return data

        with no_proxy(), wire(serve) as end, mock.patch.object(
            http.client.HTTPSConnection, "connect", connect_to(end)
        ), mock.patch.object(_Deadline, "fire", fire), mock.patch.object(http.client.HTTPResponse, "read", read):
            resp: HttpResponse = do(UrllibTransport(), "GET", "https://api.jevlin.ai/healthz", timeout_s=0.3)
        self.assertTrue(fired.is_set())
        return resp

    def test_a_body_in_full_by_its_framing_is_returned_after_the_timer(self) -> None:
        body = json.dumps(search_body(as_of=None)).encode()
        resp = self.after_the_timer(answer(body))  # Content-Length
        self.assertEqual((resp.status, resp.body, resp.error), (200, body, None))
        resp = self.after_the_timer(answer(b'{"code":"not_found"}', status_line=b"HTTP/1.1 404 Not Found"))
        self.assertEqual((resp.status, resp.body, resp.error), (404, b'{"code":"not_found"}', None))
        resp = self.after_the_timer(chunked(body))
        self.assertEqual((resp.status, resp.body, resp.error), (200, body, None))

    def test_a_close_delimited_body_after_the_timer_is_a_timeout(self) -> None:
        # its end and the deadline's shutdown look the same: fail closed
        def serve(sock: socket.socket, stop: threading.Event) -> None:
            read_request(sock)
            sock.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n" + DRIP_BODY)
            sock.shutdown(socket.SHUT_WR)
            stop.wait(30)

        resp = self.after_the_timer(serve)
        self.assertEqual((resp.status, resp.error), (None, "timeout"))

    def test_a_chunked_body_that_trickles_is_cut(self) -> None:
        with no_proxy(), wire(chunked(DRIP_BODY, drip_s=0.2)) as end, mock.patch.object(
            http.client.HTTPSConnection, "connect", connect_to(end)
        ):
            resp, took = self.timed(lambda: do(UrllibTransport(), "GET", "https://api.jevlin.ai/healthz", timeout_s=1.0))
        self.assertEqual((resp.status, resp.error), (None, "timeout"))
        self.assertLess(took, 2.5)

    def test_a_response_in_time_is_returned_and_the_timer_is_gone(self) -> None:
        before = threading.active_count()
        body = json.dumps(search_body(as_of=None)).encode()
        with no_proxy(), wire(answer(body)) as end, mock.patch.object(http.client.HTTPSConnection, "connect", connect_to(end)):
            t = UrllibTransport()
            resp, took = self.timed(lambda: do(t, "POST", "https://api.jevlin.ai/v1/search", timeout_s=1.0))
        self.assertEqual((resp.status, resp.body, resp.error), (200, body, None))
        self.assertLess(took, 1.0)
        self.assertEqual(deadline_threads(), [])
        self.assertEqual(threading.active_count(), before)

    def test_an_injected_opener_gets_no_timer(self) -> None:
        with mock.patch.object(threading, "Timer", side_effect=AssertionError("no timer for an injected opener")):
            resp = do(transport_with(FakeOpener(FakeResponse())))
        self.assertEqual(resp.status, 200)


class ShortBodyTests(unittest.TestCase):
    """A body shorter than its Content-Length is not the server's whole answer."""

    def short(self, declared: int, sent: bytes) -> Serve:
        def serve(sock: socket.socket, stop: threading.Event) -> None:
            read_request(sock)
            sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % declared + sent)
            sock.shutdown(socket.SHUT_WR)  # then the server closes
            stop.wait(30)

        return serve

    def test_a_short_body_is_a_failure_and_never_a_result(self) -> None:
        body = b'{"candidates": []}'  # 18 bytes of 38
        with no_proxy(), wire(self.short(38, body)) as end, mock.patch.object(
            http.client.HTTPSConnection, "connect", connect_to(end)
        ):
            resp = do(UrllibTransport(), "POST", "https://api.jevlin.ai/v1/search", timeout_s=5.0)
        self.assertEqual((resp.status, resp.body, resp.error), (None, b"", "request failed"))
        gate, sleep = RecorderGate(), FakeSleep()
        with no_proxy(), wire(self.short(38, body)) as end, mock.patch.object(
            http.client.HTTPSConnection, "connect", connect_to(end)
        ):
            client = Client("https://api.jevlin.ai", Secret(SENTINEL), transport=UrllibTransport(), gate=gate, sleep=sleep)
            with self.assertRaises(TransportError) as cm:
                client.search("q")
        self.assertEqual(cm.exception.reason, "request failed")
        self.assertEqual([(r.http_status, r.attempt) for r in gate.records], [(None, 1)])  # one attempt, no retry
        self.assertEqual(sleep.calls, [])

    def test_an_oversized_body_keeps_its_own_outcome(self) -> None:
        with no_proxy(), wire(self.short(MAX_BODY_BYTES + 100, b"x" * (MAX_BODY_BYTES + 1))) as end, mock.patch.object(
            http.client.HTTPSConnection, "connect", connect_to(end)
        ):
            resp = do(UrllibTransport(), "GET", "https://api.jevlin.ai/healthz", timeout_s=5.0)
        self.assertEqual((resp.status, resp.body, resp.error), (200, b"", "body too large"))

    def test_a_body_that_meets_its_length_is_returned(self) -> None:
        body = b'{"candidates": []}'
        with no_proxy(), wire(self.short(len(body), body)) as end, mock.patch.object(
            http.client.HTTPSConnection, "connect", connect_to(end)
        ):
            resp = do(UrllibTransport(), "GET", "https://api.jevlin.ai/healthz", timeout_s=5.0)
        self.assertEqual((resp.status, resp.body, resp.error), (200, body, None))


class DeadlineUnitTests(unittest.TestCase):
    def assert_cut(self, sock: socket.socket, peer: socket.socket) -> None:
        """`sock` was shut down: a read on it ends. On POSIX it returns b"" at once; on Windows a receive shutdown
        resets the connection when the next byte arrives, so the peer sends one."""
        if sys.platform != "win32":
            self.assertEqual(sock.recv(1), b"")
            return
        peer.send(b"x")
        try:
            got = sock.recv(1)
        except TimeoutError:
            self.fail("the socket was not cut")
        except OSError:
            return
        self.assertEqual(got, b"")

    def test_fire_stop_and_late_sockets(self) -> None:
        a, b = local_socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.settimeout(2.0)  # a socket that is not shut down fails the test, it does not hang it
        d = _Deadline()
        d.watch(a)
        d.fire()
        self.assert_cut(a, b)  # shut down through the duplicate
        c, e = local_socketpair()
        self.addCleanup(c.close)
        self.addCleanup(e.close)
        c.settimeout(2.0)
        d.watch(c)  # a socket that appears after the deadline is cut at once
        self.assert_cut(c, e)
        self.assertTrue(d.stop())
        self.assertTrue(d.stop())

    def test_a_deadline_stopped_in_time_never_fires(self) -> None:
        a, b = local_socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.settimeout(2.0)
        d = _Deadline()
        d.watch(a)
        self.assertFalse(d.stop())
        d.fire()  # too late: nothing happens
        b.sendall(b"x")
        self.assertEqual(a.recv(1), b"x")
        self.assertFalse(d.stop())


class RequestShapeTests(unittest.TestCase):
    def test_method_data_and_the_authorization_header(self) -> None:
        opener = FakeOpener(FakeResponse())
        t = transport_with(opener)
        do(t, "POST", url="https://api.jevlin.ai/v1/search", body=b"{}", headers={"Authorization": "Bearer " + SENTINEL, "Content-Type": "application/json"})
        req = opener.requests[0]
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.data, b"{}")
        self.assertIn("Authorization", req.unredirected_hdrs)
        self.assertNotIn("Authorization", req.headers)
        self.assertNotIn(SENTINEL, repr(req.headers) + req.full_url)

    def test_repr_has_no_header(self) -> None:
        self.assertEqual(repr(UrllibTransport()), "UrllibTransport(allow_loopback=False)")


if __name__ == "__main__":
    unittest.main()
