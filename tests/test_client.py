"""The client's request bodies, errors, constructor checks and seams."""
import json
import os
import unittest
from collections.abc import Callable
from typing import Any
from unittest import mock

from jevlin import (
    AuthError,
    Client,
    ConfigError,
    DatedGuard,
    HttpResponse,
    RateLimited,
    RequestRefused,
    Secret,
    ServerError,
    SnapshotGuardError,
    TransportError,
    UnexpectedResponse,
)
from jevlin.client import DEFAULT_BASE_URL, DEFAULT_RETRY_STATUSES
from tests.fakes import (
    CUTOFF,
    SENTINEL,
    FakeSleep,
    FakeTransport,
    RecorderGate,
    RecorderLimiter,
    candidate,
    citation,
    fetch_body,
    has_part,
    make_client,
    merged_entry,
    no_response,
    ok,
    search_body,
    status,
)

ROLLOUT = {"question_id": "q-1", "group_id": "g.1", "rollout_id": "q-1.r:3"}
SOURCE_ID = "s_" + "ab" * 16


class BodyTests(unittest.TestCase):
    def sent(self, response: HttpResponse, call: Any) -> tuple[dict[str, Any], FakeTransport]:
        transport = FakeTransport(response)
        call(make_client(transport, FakeSleep()))
        return transport.calls[0].json(), transport

    def test_six_call_shapes_send_exactly_the_given_fields(self) -> None:
        shapes: list[tuple[str, HttpResponse, Any, dict[str, Any]]] = [
            ("live search", ok(search_body(as_of=None)), lambda c: c.search("q"), {"query": "q"}),
            (
                "dated search",
                ok(search_body()),
                lambda c: c.search("q", as_of=CUTOFF),
                {"query": "q", "as_of": CUTOFF},
            ),
            (
                "every field",
                ok(search_body(merged=[])),
                lambda c: c.search(
                    "q",
                    as_of="2026-03-01T01:00:00+01:00",
                    undated="drop",
                    tier="balanced",
                    providers=["perplexity-search"],
                    max_results=10,
                    rollout=ROLLOUT,
                    view="merged",
                ),
                {
                    "query": "q",
                    "as_of": CUTOFF,
                    "undated": "drop",
                    "tier": "balanced",
                    "providers": ["perplexity-search"],
                    "max_results": 10,
                    "rollout": ROLLOUT,
                    "view": "merged",
                },
            ),
            (
                "merged view",
                ok(search_body(as_of=None, merged=[])),
                lambda c: c.search("q", view="merged"),
                {"query": "q", "view": "merged"},
            ),
            (
                "live fetch",
                ok(fetch_body(as_of=None)),
                lambda c: c.fetch(["https://example.com/a"]),
                {"pages": [{"url": "https://example.com/a"}]},
            ),
            (
                "dated fetch",
                ok(fetch_body()),
                lambda c: c.fetch(
                    [SOURCE_ID, "http://example.org/b"],
                    as_of=CUTOFF,
                    max_chars=6000,
                    offset=0,
                    rollout={"question_id": "q-1", "rollout_id": "r-1"},
                ),
                {
                    "pages": [{"source_id": SOURCE_ID}, {"url": "http://example.org/b"}],
                    "as_of": CUTOFF,
                    "max_chars": 6000,
                    "offset": 0,
                    "rollout": {"question_id": "q-1", "rollout_id": "r-1"},
                },
            ),
        ]
        for name, response, call, expected in shapes:
            with self.subTest(name):
                body, transport = self.sent(response, call)
                self.assertEqual(body, expected)
                req = transport.calls[0]
                self.assertEqual(req.method, "POST")
                self.assertEqual(req.headers["Content-Type"], "application/json")
                self.assertTrue(req.url.startswith("https://api.jevlin.ai/v1/"))
                self.assertEqual(req.timeout_s, 90.0)

    def test_the_clients_timeout_reaches_the_transport(self) -> None:
        transport = FakeTransport(ok(search_body(as_of=None)), ok(fetch_body(as_of=None)))
        client = make_client(transport, timeout_s=7)
        client.search("q")
        client.fetch(["https://example.com/a"])
        self.assertEqual([c.timeout_s for c in transport.calls], [7.0, 7.0])

    def test_a_live_search_has_no_as_of_and_no_undated_and_no_view(self) -> None:
        body, _ = self.sent(ok(search_body(as_of=None)), lambda c: c.search("q"))
        for key in ("as_of", "undated", "view", "tier", "providers", "max_results", "rollout"):
            self.assertNotIn(key, body)

    def test_routes_and_buckets(self) -> None:
        limiter = RecorderLimiter()
        gate = RecorderGate()
        transport = FakeTransport(ok(search_body(as_of=None)), ok(fetch_body(as_of=None)))
        client = make_client(transport, limiter=limiter, gate=gate)
        client.search("q")
        client.fetch(["https://example.com/a"])
        self.assertEqual([c.url.rsplit("/", 1)[-1] for c in transport.calls], ["search", "fetch"])
        self.assertEqual(limiter.events, ["enter:search", "exit:search", "enter:read", "exit:read"])
        self.assertEqual(gate.before_kinds, ["search", "read"])


class ValidationTests(unittest.TestCase):
    def refused(self, call: Any) -> None:
        transport = FakeTransport(ok(search_body(as_of=None)))
        with self.assertRaises(ValueError):
            call(make_client(transport, FakeSleep()))
        self.assertEqual(transport.calls, [])

    def test_undated_needs_as_of_or_a_guard(self) -> None:
        self.refused(lambda c: c.search("q", undated="drop"))
        transport = FakeTransport(ok(search_body()))
        make_client(transport).search("q", undated="keep", guard=DatedGuard(CUTOFF))
        self.assertEqual(transport.calls[0].json(), {"query": "q", "as_of": CUTOFF, "undated": "keep"})

    def test_undated_values(self) -> None:
        bads: list[Any] = ["Drop", "", ["drop"], 1]
        for bad in bads:
            with self.subTest(bad=repr(bad)):
                self.refused(lambda c, bad=bad: c.search("q", as_of=CUTOFF, undated=bad))

    def test_other_search_arguments(self) -> None:
        cases: list[dict[str, Any]] = [
            {"tier": "slow"},
            {"providers": []},
            {"providers": "perplexity-search"},
            {"providers": [""]},
            {"max_results": -1},
            {"max_results": True},
            {"max_results": 1.5},
            {"view": "full"},
            {"rollout": {"question_id": "q"}},
            {"rollout": {"question_id": "q", "rollout_id": "r", "extra": "x"}},
            {"rollout": {"question_id": "q w", "rollout_id": "r"}},
            {"rollout": {"question_id": "q", "rollout_id": "r" * 129}},
            {"rollout": {"question_id": "q", "rollout_id": ""}},
            {"rollout": {"question_id": "q", "rollout_id": 1}},
            {"rollout": "q"},
        ]
        for kwargs in cases:
            with self.subTest(**{k: repr(v) for k, v in kwargs.items()}):
                self.refused(lambda c, kwargs=kwargs: c.search("q", **kwargs))
        queries: list[Any] = ["", "   ", 5, "x" * 4097]
        for query in queries:
            with self.subTest(query=repr(query)[:8]):
                self.refused(lambda c, query=query: c.search(query))

    def test_a_rollout_without_group_id_is_fine(self) -> None:
        transport = FakeTransport(ok(search_body(as_of=None)))
        make_client(transport).search("q", rollout={"question_id": "q", "rollout_id": "r"})
        self.assertNotIn("group_id", transport.calls[0].json()["rollout"])

    def test_fetch_pages(self) -> None:
        url = "https://example.com/a"
        page_lists: list[Any] = [
            [],
            [f"https://example.com/{i}" for i in range(6)],
            [url, url],
            [SOURCE_ID, SOURCE_ID],
            ["ftp://example.com/a"],
            ["example.com/a"],
            ["s_xyz"],
            ["S_" + "ab" * 16],
            ["s_" + "AB" * 16],
            ["https" + "://u:p" + "@example.com/a"],
            ["https://example.com/a b"],
            ["https://"],
            url,
            [1],
            None,
            [{"url": url}],  # the API's wire shape: a ValueError, not an unhashable TypeError
            [[url]],
            [url, {"source_id": SOURCE_ID}],
        ]
        for pages in page_lists:
            with self.subTest(pages=repr(pages)[:30]):
                self.refused(lambda c, pages=pages: c.fetch(pages))
        transport = FakeTransport(ok(fetch_body(as_of=None)))
        make_client(transport).fetch([f"https://example.com/{i}" for i in range(5)])
        self.assertEqual(len(transport.calls[0].json()["pages"]), 5)

    def test_fetch_other_arguments(self) -> None:
        cases: list[dict[str, Any]] = [{"max_chars": 999}, {"max_chars": 50001}, {"max_chars": True}, {"offset": -1}, {"offset": 1.0}]
        for kwargs in cases:
            with self.subTest(**{k: repr(v) for k, v in kwargs.items()}):
                self.refused(lambda c, kwargs=kwargs: c.fetch(["https://example.com/a"], **kwargs))

    def test_guard_must_be_a_guard(self) -> None:
        self.refused(lambda c: c.search("q", guard=CUTOFF))


class DatedByDefaultTests(unittest.TestCase):
    def test_a_dated_call_without_a_guard_still_refuses_a_post_cutoff_citation(self) -> None:
        body = search_body(candidates=[candidate([citation(published="2026-03-02")])])
        with self.assertRaises(SnapshotGuardError):
            make_client(FakeTransport(ok(body))).search("q", as_of=CUTOFF)

    def test_a_dated_fetch_checks_its_echo(self) -> None:
        with self.assertRaises(SnapshotGuardError):
            make_client(FakeTransport(ok(fetch_body(as_of="2026-03-02T00:00:00Z")))).fetch(["https://example.com/a"], as_of=CUTOFF)

    def test_a_live_call_is_not_checked_and_pinned_is_off_by_default(self) -> None:
        client = make_client(FakeTransport(ok(search_body(as_of="2026-01-01T00:00:00Z"))))
        result = client.search("q")
        self.assertIsNotNone(result.as_of)
        self.assertIsNone(getattr(client, "_pinned_as_of"))


class GuardSeamTests(unittest.TestCase):
    """The guard cannot be skipped, and a dated call never goes out without as_of by accident."""

    def test_a_callers_pinned_guard_on_an_ordinary_client_still_sends_as_of(self) -> None:
        transport = FakeTransport(ok(search_body()))
        make_client(transport).search("q", guard=DatedGuard(CUTOFF, pinned=True))
        self.assertEqual(transport.calls[0].json(), {"query": "q", "as_of": CUTOFF})
        transport = FakeTransport(ok(fetch_body()))
        make_client(transport).fetch(["https://example.com/a"], guard=DatedGuard(CUTOFF, pinned=True))
        self.assertEqual(transport.calls[0].json()["as_of"], CUTOFF)

    def test_only_a_pinned_client_omits_as_of(self) -> None:
        body = search_body(source="key")
        transport = FakeTransport(ok(body), ok(body))
        client = make_client(transport, pinned_as_of=CUTOFF)
        client.search("q")
        client.search("q", guard=DatedGuard(CUTOFF, pinned=True))
        self.assertEqual([c.json() for c in transport.calls], [{"query": "q"}, {"query": "q"}])

    def test_a_pinned_cutoff_cannot_be_overridden(self) -> None:
        # A client pinned to 1 March with a caller's guard at 5 March sent no as_of and was checked
        # against 5 March
        other = "2026-03-05T00:00:00Z"
        calls: list[tuple[str, Callable[[Client], object]]] = [
            ("search guard", lambda c: c.search("q", guard=DatedGuard(other, pinned=True))),
            ("search as_of", lambda c: c.search("q", as_of=other)),
            ("fetch guard", lambda c: c.fetch(["https://example.com/a"], guard=DatedGuard(other, pinned=True))),
            ("fetch as_of", lambda c: c.fetch(["https://example.com/a"], as_of=other)),
        ]
        for name, call in calls:
            with self.subTest(name):
                transport = FakeTransport(ok(search_body()))
                with self.assertRaises(ValueError):
                    call(make_client(transport, pinned_as_of=CUTOFF))
                self.assertEqual(transport.calls, [])

    def test_a_matching_guard_on_a_pinned_client_keeps_its_provider_limits(self) -> None:
        transport = FakeTransport(ok(search_body(source="key")), ok(search_body(candidates=[candidate(provider="y")])))
        client = make_client(transport, pinned_as_of=CUTOFF)
        client.search("q", guard=DatedGuard(CUTOFF, pinned=True, allowed_providers=("perplexity-search",)))
        client.search("q", as_of="2026-03-01T01:00:00+01:00")  # the same instant
        self.assertEqual([c.json() for c in transport.calls], [{"query": "q"}, {"query": "q", "as_of": CUTOFF}])
        transport = FakeTransport(ok(search_body(candidates=[candidate(provider="y")], source="key")))
        with self.assertRaises(SnapshotGuardError):
            make_client(transport, pinned_as_of=CUTOFF).search(
                "q", guard=DatedGuard(CUTOFF, pinned=True, allowed_providers=("perplexity-search",))
            )

    def test_a_pinned_clients_search_and_fetch_check_the_reply(self) -> None:
        # a pinned body has no as_of, so only the guard search() and fetch() pass on checks the reply
        late = search_body(candidates=[candidate([citation(published="2026-03-09")])], source="key")
        with self.assertRaises(SnapshotGuardError):
            make_client(FakeTransport(ok(late)), pinned_as_of=CUTOFF).search("q")
        with self.assertRaises(SnapshotGuardError):
            make_client(FakeTransport(ok(fetch_body(as_of="2026-06-01T00:00:00Z"))), pinned_as_of=CUTOFF).fetch(
                ["https://example.com/a"]
            )

    def test_send_applies_the_default_guard_to_a_dated_body(self) -> None:
        late = search_body(candidates=[candidate([citation(published="2026-03-09")])])
        with self.assertRaises(SnapshotGuardError):
            make_client(FakeTransport(ok(late)))._send("POST", "/v1/search", {"query": "q", "as_of": CUTOFF})
        with self.assertRaises(SnapshotGuardError):
            make_client(FakeTransport(ok(fetch_body(as_of="2026-03-02T00:00:00Z"))))._send(
                "POST", "/v1/fetch", {"pages": [{"url": "https://example.com/a"}], "as_of": CUTOFF}
            )
        # the request side too: a field the package does not build is refused before anything is sent
        transport = FakeTransport(ok(search_body()))
        with self.assertRaises(SnapshotGuardError):
            make_client(transport)._send("POST", "/v1/search", {"query": "q", "as_of": CUTOFF, "trace": {}})
        self.assertEqual(transport.calls, [])

    def test_send_refuses_an_as_of_that_is_not_a_cutoff(self) -> None:
        bad: list[object] = ["2026-03-01", "not a time", 5, None]
        for as_of in bad:
            with self.subTest(as_of=repr(as_of)):
                transport = FakeTransport(ok(search_body()))
                with self.assertRaises(ValueError):
                    make_client(transport)._send("POST", "/v1/search", {"query": "q", "as_of": as_of})
                self.assertEqual(transport.calls, [])

    def test_send_refuses_a_path_with_a_query_fragment_or_trailing_slash(self) -> None:
        # "/v1/search?x=1" with kind="search" would otherwise go out without the default guard
        late = search_body(candidates=[candidate([citation(published="2026-03-09")])])
        for path in ("/v1/search?x=1", "/v1/search#a", "/v1/search/", "/v1/fetch/", "/v1/example?x=1", "/"):
            with self.subTest(path=path):
                transport = FakeTransport(ok(late))
                gate = RecorderGate()
                with self.assertRaises(ValueError) as cm:
                    make_client(transport, gate=gate)._send("POST", path, {"query": "q", "as_of": CUTOFF}, kind="search")
                self.assertEqual(str(cm.exception), "a path has no query, no fragment and no trailing slash")
                self.assertEqual((transport.calls, gate.records), ([], []))

    def test_other_routes_get_no_default_guard(self) -> None:
        transport = FakeTransport(ok({"id": "rk_example", "as_of": CUTOFF}))
        reply = make_client(transport)._send("POST", "/v1/example", {"as_of": CUTOFF}, kind="search")
        self.assertEqual(reply.body["id"], "rk_example")


class ErrorTests(unittest.TestCase):
    def expect_failure(self, response: HttpResponse, exc_type: type[BaseException]) -> Any:
        transport = FakeTransport(response, response)
        with self.assertRaises(exc_type) as cm:
            make_client(transport, FakeSleep()).search("q")
        return cm.exception

    def test_auth_statuses(self) -> None:
        for code in (401, 402, 403):
            with self.subTest(code=code):
                exc = self.expect_failure(status(code, err="spend_ceiling"), AuthError)
                self.assertEqual((exc.status, exc.code), (code, "spend_ceiling"))

    def test_other_4xx_is_refused_with_the_services_code(self) -> None:
        for code in (400, 404, 409, 422):
            with self.subTest(code=code):
                exc = self.expect_failure(status(code, err="invalid_request"), RequestRefused)
                self.assertEqual((exc.status, exc.code), (code, "invalid_request"))

    def test_a_code_with_a_bad_shape_is_dropped(self) -> None:
        exc = self.expect_failure(status(400, err="has space"), RequestRefused)
        self.assertIsNone(exc.code)

    def test_no_http_response(self) -> None:
        exc = self.expect_failure(no_response("connection failed"), TransportError)
        self.assertIsNone(exc.status)

    def test_unexpected_statuses_and_bodies(self) -> None:
        for code in (100, 101, 201, 204, 206, 301, 302, 304, 307, 308, 600, 999):
            with self.subTest(code=code):
                exc = self.expect_failure(HttpResponse(status=code, body=b"{}"), UnexpectedResponse)
                self.assertEqual(exc.status, code)
        for body in (b"not json", b"[1]", b"null", b"", b'{"x": NaN}', b"\xff\xfe"):
            with self.subTest(body=body):
                self.expect_failure(HttpResponse(status=200, body=body), UnexpectedResponse)

    def test_request_id_comes_from_the_body_then_the_header_and_is_checked(self) -> None:
        exc = self.expect_failure(
            HttpResponse(status=400, body=json.dumps({"request_id": "body-1"}).encode(), headers={"x-request-id": "hdr-1"}),
            RequestRefused,
        )
        self.assertEqual(exc.request_id, "body-1")
        exc = self.expect_failure(HttpResponse(status=400, body=b"{}", headers={"X-Request-Id": "hdr-1"}), RequestRefused)
        self.assertEqual(exc.request_id, "hdr-1")
        exc = self.expect_failure(HttpResponse(status=400, body=b"{}", headers={"x-request-id": "bad id"}), RequestRefused)
        self.assertIsNone(exc.request_id)
        result = make_client(FakeTransport(ok(search_body(as_of=None, request_id="a" * 129), {"x-request-id": "hdr-2"}))).search("q")
        self.assertEqual(result.request_id, "hdr-2")

    def test_a_5xx_is_retried_once_by_default(self) -> None:
        transport = FakeTransport(status(500), status(500))
        with self.assertRaises(ServerError):
            make_client(transport, FakeSleep()).search("q")
        self.assertEqual(len(transport.calls), 2)

    def test_the_default_retry_statuses(self) -> None:
        self.assertEqual(DEFAULT_RETRY_STATUSES, frozenset({429, *range(500, 600)}))

    def test_retry_statuses_governs_every_retry(self) -> None:
        # a caller that passes a narrower set gets no retry it did not ask for
        for code, exc_type in ((503, ServerError), (500, ServerError), (429, RateLimited)):
            with self.subTest(code=code):
                transport = FakeTransport(status(code, {"Retry-After": "5"}), ok(search_body(as_of=None)))
                sleep = FakeSleep()
                with self.assertRaises(exc_type) as cm:
                    make_client(transport, sleep)._send("POST", "/v1/search", {"query": "q"}, retry_statuses=frozenset())
                self.assertIs(type(cm.exception), exc_type)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(sleep.calls, [])
        transport = FakeTransport(status(429, {"Retry-After": "5"}))
        with self.assertRaises(RateLimited) as rl:
            make_client(transport)._send("POST", "/v1/search", {"query": "q"}, retry_statuses=frozenset())
        self.assertEqual(rl.exception.retry_after_s, 5.0)
        # a set with one 5xx retries that one only
        transport = FakeTransport(status(503), ok(search_body(as_of=None)))
        make_client(transport)._send("POST", "/v1/search", {"query": "q"}, retry_statuses=frozenset({503}))
        self.assertEqual(len(transport.calls), 2)
        transport = FakeTransport(status(502), ok(search_body(as_of=None)))
        with self.assertRaises(ServerError):
            make_client(transport)._send("POST", "/v1/search", {"query": "q"}, retry_statuses=frozenset({503}))
        self.assertEqual(len(transport.calls), 1)

    def test_a_send_to_an_unknown_route_needs_a_kind(self) -> None:
        client = make_client(FakeTransport(ok({"ok": True}), ok({"run_keys": []}), ok({"id": "rk1", "revoked": True})))
        with self.assertRaises(ValueError):
            client._send("GET", "/v1/other", None)
        reply = client._send("GET", "/v1/other", None, kind="read")
        self.assertEqual(reply.body, {"ok": True})
        # the run-key routes are the one exception: recognised by path, they take no kind
        self.assertEqual(client._send("GET", "/v1/run-keys", None).body, {"run_keys": []})
        self.assertEqual(client._send("DELETE", "/v1/run-keys/rk1", None).body, {"id": "rk1", "revoked": True})
        for method, path in (("GET", "/v1/run-keys"), ("DELETE", "/v1/run-keys/rk1")):
            with self.subTest(method=method, path=path):
                with self.assertRaises(ValueError):
                    client._send(method, path, None, kind="read")


class RecordTests(unittest.TestCase):
    def test_the_record_reads_cost_and_cache_hit_from_a_200(self) -> None:
        gate = RecorderGate()
        transport = FakeTransport(
            status(429, {"Retry-After": "5", "X-Request-Id": "r-429"}),
            ok(search_body(as_of=None, cost=1234, cache_hit=True)),
            ok(search_body(as_of=None, cost=None)),
            ok(search_body(as_of=None, cost=-5, cache_hit=False)),
        )
        client = make_client(transport, FakeSleep(), gate=gate)
        client.search("q")
        client.search("q")
        client.search("q")
        got = [(r.attempt, r.http_status, r.request_id, r.cost_micros, r.cache_hit, r.kind) for r in gate.records]
        self.assertEqual(
            got,
            [
                (1, 429, "r-429", None, None, "search"),
                (2, 200, "req-0001", 1234, True, "search"),
                (1, 200, "req-0001", None, False, "search"),
                (1, 200, "req-0001", None, False, "search"),
            ],
        )

    def test_a_cost_that_is_a_bool_is_no_cost(self) -> None:
        gate = RecorderGate()
        make_client(FakeTransport(ok(search_body(as_of=None, cost=True))), gate=gate).search("q")
        self.assertIsNone(gate.records[0].cost_micros)

    def test_a_record_with_no_response_has_no_status(self) -> None:
        gate = RecorderGate()
        with self.assertRaises(TransportError):
            make_client(FakeTransport(no_response()), gate=gate).search("q")
        self.assertEqual([(r.http_status, r.attempt) for r in gate.records], [(None, 1)])


class DefaultClientTests(unittest.TestCase):
    def test_the_default_base_url_and_a_key_from_the_environment(self) -> None:
        self.assertEqual(DEFAULT_BASE_URL, "https://api.jevlin.ai")
        transport = FakeTransport(ok(search_body(as_of=None)))
        with mock.patch.dict(os.environ, {"JEVLIN_API_KEY": SENTINEL}):
            Client(transport=transport).search("q")
        call = transport.calls[0]
        self.assertEqual(call.url, "https://api.jevlin.ai/v1/search")
        self.assertEqual(call.headers["Authorization"], "Bearer " + SENTINEL)

    def test_no_key_and_no_variable_is_a_config_error_without_the_key(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "JEVLIN_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ConfigError) as cm:
                Client()
        self.assertFalse(has_part(str(cm.exception) + repr(cm.exception)))

    def test_a_bad_variable_is_a_config_error_that_does_not_name_it(self) -> None:
        bad = SENTINEL + " " + SENTINEL
        with mock.patch.dict(os.environ, {"JEVLIN_API_KEY": bad}):
            with self.assertRaises(ConfigError) as cm:
                Client()
        self.assertFalse(has_part(str(cm.exception) + repr(cm.exception)))

    def test_a_str_key_is_still_refused_and_a_positional_secret_still_works(self) -> None:
        with mock.patch.dict(os.environ, {"JEVLIN_API_KEY": SENTINEL}):
            with self.assertRaises(ValueError) as cm:
                Client("https://api.jevlin.ai", SENTINEL)  # type: ignore[arg-type]
        self.assertFalse(has_part(str(cm.exception)))
        Client("https://api.jevlin.ai", Secret(SENTINEL))


class EchoedKeyTests(unittest.TestCase):
    """A server that echoes the active key must not get it into any result."""

    def test_the_quickstart_print_expression_never_shows_an_echoed_key(self) -> None:
        cand = candidate()
        cand["answer"] = "echo " + SENTINEL + " end"
        body = search_body(as_of=None, candidates=[cand])
        body[SENTINEL] = "key as an object key " + SENTINEL
        transport = FakeTransport(ok(body))
        with mock.patch.dict(os.environ, {"JEVLIN_API_KEY": SENTINEL}):
            result = Client(transport=transport).search("example query")
        shown = str(result.candidates)  # print(Client().search(...).candidates)
        self.assertFalse(has_part(shown))
        self.assertIn("<redacted>", shown)
        self.assertFalse(has_part(repr(result.raw)))
        self.assertIn("<redacted>", repr(result.raw))

    def test_the_readme_first_search_never_prints_an_echoed_key(self) -> None:
        page = merged_entry(url="https://example.com/" + SENTINEL)
        page["found_by"] = [{"provider": "echo-" + SENTINEL, "rank": 1}]
        transport = FakeTransport(ok(search_body(as_of=None, merged=[page])))
        with mock.patch.dict(os.environ, {"JEVLIN_API_KEY": SENTINEL}):
            result = Client(transport=transport).search("example query", view="merged")
        # the README's first search: print(page.url, sorted({found.provider for found in page.found_by}))
        shown = " ".join(str((p.url, sorted({found.provider for found in p.found_by}))) for p in result.merged)
        self.assertFalse(has_part(shown))
        self.assertEqual(shown.count("<redacted>"), 2)

    def test_a_page_content_that_echoes_the_key_is_scrubbed(self) -> None:
        page = fetch_body()["pages"]
        assert isinstance(page, list)
        page[0]["content"] = "before " + SENTINEL + " after"
        result = make_client(FakeTransport(ok(fetch_body(as_of=None, pages=page)))).fetch(["https://example.com/a"])
        self.assertFalse(has_part(repr(result.pages)))
        self.assertFalse(has_part(repr(result.raw)))
        self.assertEqual(result.pages[0].text, "before <redacted> after")

    def test_a_key_that_looks_like_a_late_date_does_not_hide_it(self) -> None:
        date_key = "2026-03-05T00:00:00Z"  # a 20-character key: after the 1 March cutoff
        pages = fetch_body()["pages"]
        assert isinstance(pages, list)
        pages[0]["published"] = date_key
        client = Client("https://api.jevlin.ai", Secret(date_key), transport=FakeTransport(ok(fetch_body(pages=pages))))
        with self.assertRaises(UnexpectedResponse) as cm:
            client.fetch(["https://example.com/a"], as_of=CUTOFF)
        self.assertIn("echoed the API key in a date field", str(cm.exception))
        # the same response under another key is the guard's refusal, as before
        other = Client("https://api.jevlin.ai", Secret(SENTINEL), transport=FakeTransport(ok(fetch_body(pages=pages))))
        with self.assertRaises(SnapshotGuardError):
            other.fetch(["https://example.com/a"], as_of=CUTOFF)
        cand = candidate([citation(published=date_key)])
        client = Client(
            "https://api.jevlin.ai", Secret(date_key), transport=FakeTransport(ok(search_body(candidates=[cand])))
        )
        with self.assertRaises(UnexpectedResponse):
            client.search("q", as_of=CUTOFF)

    def test_two_keys_that_become_equal_refuse_the_response(self) -> None:
        body = search_body(as_of=None)
        body[SENTINEL] = "one"
        body["<redacted>"] = "two"
        with self.assertRaises(UnexpectedResponse) as cm:
            make_client(FakeTransport(ok(body))).search("q")
        self.assertIn("equal once the API key is removed", str(cm.exception))
        self.assertFalse(has_part(str(cm.exception)))

    def test_a_short_key_is_not_scrubbed(self) -> None:
        short = "sr-" + "short123456"
        self.assertLess(len(short), 15 + 1)
        cand = candidate()
        cand["answer"] = "has " + short
        transport = FakeTransport(ok(search_body(as_of=None, candidates=[cand])))
        result = Client("https://api.jevlin.ai", Secret(short), transport=transport).search("q")
        self.assertIn(short, str(result.candidates))


class BaseUrlTests(unittest.TestCase):
    def make(self, url: str, **kw: Any) -> Client:
        return Client(url, Secret(SENTINEL), **kw)

    def test_known_services_are_accepted(self) -> None:
        for url in ("https://api.jevlin.ai", "https://api.jevlin.ai/", "https://API.JEVLIN.AI"):
            with self.subTest(url=url):
                self.make(url)
        transport = FakeTransport(ok(search_body(as_of=None)))
        Client("https://api.jevlin.ai/", Secret(SENTINEL), transport=transport).search("q")
        self.assertEqual(transport.calls[0].url, "https://api.jevlin.ai/v1/search")

    def test_only_the_hosted_api_is_a_known_service(self) -> None:
        other = "https://" + "internal-example.test"
        with self.assertRaises(ValueError):
            self.make(other)
        self.make(other, allow_custom_base_url=True)

    def test_bad_urls_are_refused(self) -> None:
        for url in (
            "http://api.jevlin.ai",
            "https" + "://u:p" + "@api.jevlin.ai",
            "https://api.jevlin.ai/v1",
            "https://api.jevlin.ai//",
            "https://api.jevlin.ai?x=1",
            "https://api.jevlin.ai?",
            "https://api.jevlin.ai#f",
            "https://api.jevlin.ai:8443",
            "https://" + "api.jevlin.ai.example.com",
            "https://" + "evilapi.jevlin.ai",
            "https://" + "xapi.jevlin.ai",
            "https://" + "jevlin.ai",
            "https://example.com",
            "https://",
            "ftp://api.jevlin.ai",
            "api.jevlin.ai",
            "",
            "https://api.jevlin.ai\\@example.com",
            "https://api.jevlin.ai ",
            " https://api.jevlin.ai",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError) as cm:
                    self.make(url)
                if url:
                    self.assertNotIn(url.strip(), str(cm.exception))

    def test_custom_hosts_need_the_flag_and_still_no_path_or_userinfo(self) -> None:
        self.make("https://example.com", allow_custom_base_url=True)
        self.make("https://example.com:8443", allow_custom_base_url=True)
        for url in ("http://example.com", "https" + "://u" + "@example.com", "https://example.com/x", "https://example.com?x"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    self.make(url, allow_custom_base_url=True)

    def test_loopback_needs_its_own_flag_a_port_and_the_exact_host(self) -> None:
        for url in ("http://127.0.0.1:8080", "http://localhost:8080"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    self.make(url)
                with self.assertRaises(ValueError):
                    self.make(url, allow_custom_base_url=True)
                self.make(url, allow_loopback=True)
        for url in (
            "http://127.0.0.1",
            "http://127.0.0.1:0",
            "http://127.0.0.1:70000",
            "http://" + "127.0.0.2:80",
            "http://" + "localhost.example.com:80",
            "http://" + "127.0.0.1.example.com:80",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    self.make(url, allow_loopback=True)

    def test_the_key_must_be_a_secret(self) -> None:
        with self.assertRaises(ValueError):
            Client("https://api.jevlin.ai", 123)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
