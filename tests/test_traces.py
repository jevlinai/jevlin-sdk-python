"""Traces and feedback: paths, queries, bodies, statuses and answers, checked against the API's OpenAPI contract
(`TraceList`, `TraceSummary`, `TraceDetail`, `FeedbackRequest`)."""
import asyncio
import datetime as dt
import unittest
import urllib.parse
from typing import Any

from jevlin import (
    AsyncClient,
    AuthError,
    FeedbackEvent,
    HttpResponse,
    RateLimited,
    RequestRefused,
    Secret,
    ServerError,
    TraceSummary,
    TransportError,
    UnexpectedResponse,
)
from jevlin.guard import DatedGuard
from jevlin.rl import RunBudget
from tests.fakes import (
    BASE_URL,
    CUTOFF,
    SENTINEL,
    FakeSleep,
    FakeTransport,
    LogCapture,
    RecorderLimiter,
    has_part,
    make_client,
    no_response,
    ok,
    search_body,
    status,
)

TRACE_ID = "0190b0c2-1111-7abc-8def-0123456789ab"
SUMMARY_ROW = {
    "trace_id": TRACE_ID,
    "at": "2026-01-02T03:04:05.123Z",
    "query": "an invented query",
    "tier": "balanced",
    "mode": "rank",
    "provider_set": "balanced",
    "providers": ["exa", "brave"],
    "chosen": "exa",
    "statuses": ["ok", "timeout"],
    "cost_micros": 5300,
    "latency_ms": 812,
    "cache_hit": True,
    "deadline_hit": True,
    "pending": 1,
    "contested": True,
    "as_of": "2025-01-01T00:00:00Z",
    "rollout": {"question_id": "q1", "rollout_id": "r1"},
    "later_field": 7,
}
WINDOW = {"ttl": "1h0m0s", "max_entries": 100, "durable": True, "durable_ttl": "720h0m0s"}
PAGE = {"traces": [SUMMARY_ROW], "count": 1, "next_before": TRACE_ID, "window": WINDOW, "later_field": "x"}
DETAIL = {
    "trace_id": TRACE_ID,
    "stored_at": "2026-01-02T03:04:05.123Z",
    "expires_at": "2026-02-01T03:04:05.123Z",
    "summary": {"pending": 1},
    "response": search_body(as_of=None),
    "live_thinking": {"exa": [{"step": "reading"}]},
    "later_field": True,
}
ACCEPTED = HttpResponse(status=202, body=b"")


def query_of(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)


class ListTests(unittest.TestCase):
    def test_a_bare_list_is_a_get_with_no_query_and_no_body(self) -> None:
        t = FakeTransport(ok(PAGE))
        page = make_client(t).traces.list()
        call = t.calls[0]
        self.assertEqual((call.method, call.url, call.body), ("GET", BASE_URL + "/v1/traces", None))
        self.assertEqual((page.count, page.next_before, page.window), (1, TRACE_ID, WINDOW))
        row = page.traces[0]
        self.assertEqual((row.trace_id, row.at, row.query), (TRACE_ID, SUMMARY_ROW["at"], "an invented query"))
        self.assertEqual((row.tier, row.mode, row.provider_set, row.chosen), ("balanced", "rank", "balanced", "exa"))
        self.assertEqual((row.providers, row.statuses), (("exa", "brave"), ("ok", "timeout")))
        self.assertEqual((row.cost_micros, row.latency_ms, row.pending), (5300, 812, 1))
        self.assertEqual((row.cache_hit, row.deadline_hit, row.contested), (True, True, True))
        self.assertEqual((row.as_of, row.rollout), ("2025-01-01T00:00:00Z", SUMMARY_ROW["rollout"]))
        self.assertEqual((page.raw["later_field"], row.raw["later_field"]), ("x", 7))

    def test_the_two_flags_are_read_apart(self) -> None:
        row = TraceSummary.from_wire({"cache_hit": True, "deadline_hit": False})
        self.assertEqual((row.cache_hit, row.deadline_hit), (True, False))

    def test_absent_fields_are_tolerated(self) -> None:
        row = TraceSummary.from_wire({})
        self.assertEqual((row.trace_id, row.query, row.chosen, row.as_of, row.rollout), ("", None, None, None, None))
        self.assertEqual((row.providers, row.statuses, row.pending, row.cache_hit), ((), (), 0, False))
        page = make_client(FakeTransport(ok({}))).traces.list()
        self.assertEqual((page.traces, page.count, page.next_before, page.window), ((), 0, "", {}))

    def test_every_parameter_is_sent_in_the_query(self) -> None:
        t = FakeTransport(ok(PAGE))
        make_client(t).traces.list(
            limit=200, before=TRACE_ID, since=dt.datetime(2026, 1, 1, tzinfo=dt.UTC), until="2026-02-01T02:00:00+02:00"
        )
        self.assertTrue(t.calls[0].url.startswith(BASE_URL + "/v1/traces?"))
        self.assertEqual(
            query_of(t.calls[0].url),
            {"limit": ["200"], "before": [TRACE_ID], "since": ["2026-01-01T00:00:00Z"], "until": ["2026-02-01T00:00:00Z"]},
        )

    def test_before_is_a_string_as_given_or_an_aware_datetime(self) -> None:
        t = FakeTransport(ok(PAGE), ok(PAGE))
        client = make_client(t)
        client.traces.list(before="2026-01-01T00:00:00.5+01:00")
        client.traces.list(before=dt.datetime(2026, 1, 1, 1, tzinfo=dt.timezone(dt.timedelta(hours=1))), limit=1)
        self.assertEqual(query_of(t.calls[0].url), {"before": ["2026-01-01T00:00:00.5+01:00"]})
        self.assertEqual(query_of(t.calls[1].url), {"before": ["2026-01-01T00:00:00Z"], "limit": ["1"]})

    def test_bad_list_input_sends_nothing(self) -> None:
        t = FakeTransport()
        traces = make_client(t).traces
        kw: dict[str, Any]
        for kw in (
            {"limit": 0}, {"limit": 201}, {"limit": True}, {"limit": "5"}, {"before": ""}, {"before": 5},
            {"before": dt.datetime(2026, 1, 1)}, {"since": "2026-01-01"}, {"until": dt.datetime(2026, 1, 1)},
        ):  # fmt: skip
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                traces.list(**kw)
        self.assertEqual(t.calls, [])


class GetTests(unittest.TestCase):
    def test_get_reads_one_trace_by_its_path(self) -> None:
        t = FakeTransport(ok(DETAIL, {"x-request-id": "req-9"}), ok({"trace_id": "a"}))
        client = make_client(t)
        got = client.traces.get(TRACE_ID)
        call = t.calls[0]
        self.assertEqual((call.method, call.url, call.body), ("GET", f"{BASE_URL}/v1/traces/{TRACE_ID}", None))
        self.assertEqual((got.trace_id, got.stored_at, got.expires_at), (TRACE_ID, DETAIL["stored_at"], DETAIL["expires_at"]))
        self.assertEqual((got.summary, got.response), (DETAIL["summary"], DETAIL["response"]))
        self.assertEqual(got.live_thinking, DETAIL["live_thinking"])
        self.assertIs(got.raw["later_field"], True)
        bare = client.traces.get("a")
        self.assertEqual((bare.stored_at, bare.summary, bare.response, bare.live_thinking), (None, {}, {}, None))

    def test_an_unsafe_trace_id_sends_nothing(self) -> None:
        t = FakeTransport(ok(DETAIL))
        traces = make_client(t).traces
        for bad in ("", ".", "..", "a/b", "a?b=1", "a#b", "a%2e", "a b", "a\n", "x" * 129, None, 5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                traces.get(bad)  # type: ignore[arg-type]
        self.assertEqual(t.calls, [])
        traces.get("Az09_-" + "x" * 122)
        self.assertEqual(len(t.calls), 1)

    def test_no_date_guard_covers_a_stored_answer(self) -> None:
        t = FakeTransport(ok(DETAIL))
        got = make_client(t, pinned_as_of=CUTOFF).traces.get(TRACE_ID)
        self.assertEqual(got.response, DETAIL["response"])  # a live answer, returned as it was
        self.assertIsNone(t.calls[0].body)


class FeedbackTests(unittest.TestCase):
    def test_feedback_sends_the_contract_body(self) -> None:
        t = FakeTransport(ACCEPTED)
        make_client(t).feedback(
            TRACE_ID,
            [
                FeedbackEvent("result.cited", url="https://example.com/a", provider="exa"),
                FeedbackEvent("session.abandoned"),
                {"type": "answer.accepted"},
                {"type": "result.rejected", "url": "https://example.com/b", "provider": None},
                {"type": "a.later.type"},
            ],
        )
        call = t.calls[0]
        self.assertEqual((call.method, call.url), ("POST", BASE_URL + "/v1/feedback"))
        self.assertEqual(
            call.json(),
            {
                "trace_id": TRACE_ID,
                "events": [
                    {"type": "result.cited", "url": "https://example.com/a", "provider": "exa"},
                    {"type": "session.abandoned"},
                    {"type": "answer.accepted"},
                    {"type": "result.rejected", "url": "https://example.com/b"},
                    {"type": "a.later.type"},
                ],
            },
        )

    def test_a_202_is_success_whatever_its_body(self) -> None:
        for body, error in ((b"", None), (b"accepted", None), (b'{"ok":true}', None), (b"", "body too large")):
            t = FakeTransport(HttpResponse(status=202, body=body, error=error))
            with self.subTest(body=body, error=error):
                make_client(t).feedback(TRACE_ID, [{"type": "judge.agree"}])
                self.assertEqual(len(t.calls), 1)

    def test_a_202_body_is_not_read(self) -> None:
        # two object keys that would be equal once the client's key is removed: refused if the body were read
        body = ('{"%s":1,"<redacted>":2}' % SENTINEL).encode()
        make_client(FakeTransport(HttpResponse(status=202, body=body))).feedback(TRACE_ID, [{"type": "judge.agree"}])

    def test_a_result_event_without_a_url_is_refused(self) -> None:
        t = FakeTransport(ACCEPTED)
        for kind in ("result.fetched", "result.cited", "result.rejected"):
            with self.subTest(kind), self.assertRaises(ValueError):
                make_client(t).feedback(TRACE_ID, [{"type": kind}])
        self.assertEqual(t.calls, [])

    def test_a_200_is_not_the_answer_to_feedback(self) -> None:
        with self.assertRaises(UnexpectedResponse):
            make_client(FakeTransport(ok({}))).feedback(TRACE_ID, [{"type": "judge.agree"}])

    def test_bad_feedback_sends_nothing(self) -> None:
        t = FakeTransport()
        client = make_client(t)
        one = {"type": "judge.agree"}
        bad: tuple[Any, ...] = (
            [], None, "judge.agree", one, [one] * 65, ["judge.agree"], [{}], [{"type": ""}], [{"type": 5}],
            [{"type": "judge.agree", "note": "x"}], [{"type": "result.cited"}], [{"type": "result.fetched", "url": ""}],
            [FeedbackEvent("result.rejected")], [{"type": "judge.agree", "url": 5}], [{"type": "judge.agree", "provider": 5}],
        )  # fmt: skip
        for events in bad:
            with self.subTest(events=str(events)[:60]), self.assertRaises(ValueError):
                client.feedback(TRACE_ID, events)
        for trace_id in ("", None, 5):
            with self.subTest(trace_id=trace_id), self.assertRaises(ValueError):
                client.feedback(trace_id, [one])  # type: ignore[arg-type]
        self.assertEqual(t.calls, [])

    def test_sixty_four_events_are_accepted(self) -> None:
        t = FakeTransport(ACCEPTED)
        make_client(t).feedback(TRACE_ID, [{"type": "judge.agree"}] * 64)
        self.assertEqual(len(t.calls[0].json()["events"]), 64)

    def test_a_429_is_retried(self) -> None:
        sleep = FakeSleep()
        t = FakeTransport(status(429, {"Retry-After": "7"}, "rate_limited"), ACCEPTED)
        make_client(t, sleep=sleep).feedback(TRACE_ID, [{"type": "judge.agree"}])
        self.assertEqual((len(t.calls), sleep.calls), (2, [7.0]))

    def test_a_5xx_is_not_retried(self) -> None:
        t = FakeTransport(status(503, None, "overloaded"), ACCEPTED)
        with self.assertRaises(ServerError):
            make_client(t).feedback(TRACE_ID, [{"type": "judge.agree"}])
        self.assertEqual(len(t.calls), 1)

    def test_a_lost_connection_is_not_retried(self) -> None:
        t = FakeTransport(no_response("connection failed"), ACCEPTED)
        with self.assertRaises(TransportError):
            make_client(t).feedback(TRACE_ID, [{"type": "judge.agree"}])
        self.assertEqual(len(t.calls), 1)


class ErrorTests(unittest.TestCase):
    def test_each_documented_error_is_its_exception(self) -> None:
        cases: tuple[tuple[str, int, str, type[Exception]], ...] = (
            ("list", 400, "invalid_request", RequestRefused),
            ("list", 401, "bad_key", AuthError),
            ("list", 403, "pinned_key_dated_only", AuthError),
            ("list", 404, "traces_disabled", RequestRefused),
            ("list", 429, "rate_limited", RateLimited),
            ("get", 401, "bad_key", AuthError),
            ("get", 403, "scope", AuthError),
            ("get", 404, "trace_not_found", RequestRefused),
            ("feedback", 400, "malformed_json", RequestRefused),
            ("feedback", 401, "bad_key", AuthError),
            ("feedback", 403, "pinned_key_dated_only", AuthError),
            ("feedback", 404, "trace_not_found", RequestRefused),
            ("feedback", 408, "body_timeout", RequestRefused),
        )
        for call, code, name, expected in cases:
            t = FakeTransport(status(code, {"Retry-After": "9999"}, name))
            client = make_client(t)
            with self.subTest(call=call, code=code), self.assertRaises(expected) as cm:
                if call == "list":
                    client.traces.list()
                elif call == "get":
                    client.traces.get(TRACE_ID)
                else:
                    client.feedback(TRACE_ID, [{"type": "judge.agree"}])
            self.assertEqual((getattr(cm.exception, "status", None), getattr(cm.exception, "code", None)), (code, name))

    def test_the_reads_retry_a_5xx_once(self) -> None:
        t = FakeTransport(status(500), ok(PAGE), status(500), ok(DETAIL))
        client = make_client(t)
        client.traces.list()
        client.traces.get(TRACE_ID)
        self.assertEqual(len(t.calls), 4)


class SeamTests(unittest.TestCase):
    def test_no_slot_and_no_gate(self) -> None:
        limiter = RecorderLimiter()
        t = FakeTransport(ok(PAGE), ok(DETAIL), ACCEPTED)
        client = make_client(t, gate=RunBudget(max_searches=0, max_reads=0), limiter=limiter)
        client.traces.list()
        client.traces.get(TRACE_ID)
        client.feedback(TRACE_ID, [{"type": "judge.agree"}])
        self.assertEqual((limiter.events, len(t.calls)), ([], 3))

    def test_the_seam_refuses_what_these_routes_do_not_take(self) -> None:
        t = FakeTransport()
        client = make_client(t)
        routes = (("GET", "/v1/traces"), ("GET", "/v1/traces/abc"), ("POST", "/v1/feedback"))
        kw: dict[str, Any]
        for method, path in routes:
            for kw in ({"kind": "search"}, {"guard": DatedGuard(CUTOFF)}):
                with self.subTest(path=path, kw=list(kw)), self.assertRaises(ValueError):
                    client._send(method, path, None, **kw)
        for method, path in (("POST", "/v1/traces"), ("DELETE", "/v1/traces/abc"), ("GET", "/v1/feedback")):
            with self.subTest(method=method, path=path), self.assertRaises(ValueError):
                client._send(method, path, None)
        for method, path in (("GET", "/v1/traces/abc"), ("POST", "/v1/feedback")):
            with self.subTest(query_on=path), self.assertRaises(ValueError):
                client._send(method, path, None, query={"limit": "1"})
        with self.assertRaises(ValueError):
            client._send("GET", "/v1/traces", {"a": 1})
        for path in ("/v1/traces/..", "/v1/traces/a.b", "/v1/traces/a/b"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                client._send("GET", path, None)
        for method, path in (("GET", "/v1/traces"), ("GET", "/v1/feedback")):
            with self.subTest(success_202_on=path), self.assertRaises(ValueError):
                client._send(method, path, None, success=202)
        self.assertEqual(t.calls, [])


class KeyTests(unittest.TestCase):
    def assert_clean(self, *texts: str) -> None:
        for text in texts:
            self.assertFalse(has_part(text), text)

    def test_an_echoed_key_never_reaches_a_result(self) -> None:
        row = {**SUMMARY_ROW, "query": SENTINEL, "later_field": SENTINEL}
        t = FakeTransport(
            ok({**PAGE, "traces": [row], "next_before": SENTINEL}, {"x-request-id": SENTINEL}),
            ok({**DETAIL, "response": {"query": SENTINEL}, SENTINEL: SENTINEL}),
        )
        client = make_client(t)
        page = client.traces.list()
        one = client.traces.get(TRACE_ID)
        self.assert_clean(repr(page), repr(page.raw), repr(one), repr(one.raw), repr(client.traces))

    def test_an_echoed_key_never_reaches_an_error(self) -> None:
        calls: tuple[str, ...] = ("list", "get", "feedback")
        for call in calls:
            body = ('{"error":"%s","code":"%s","request_id":"%s"}' % (SENTINEL, SENTINEL, SENTINEL)).encode()
            t = FakeTransport(HttpResponse(status=404, body=body, headers={"x-request-id": SENTINEL}))
            client = make_client(t)
            with self.subTest(call=call), LogCapture().active() as logs, self.assertRaises(RequestRefused) as cm:
                if call == "list":
                    client.traces.list()
                elif call == "get":
                    client.traces.get(TRACE_ID)
                else:
                    client.feedback(TRACE_ID, [{"type": "judge.agree"}])
            self.assert_clean(str(cm.exception), repr(cm.exception), repr(vars(cm.exception)), logs.text())

    def test_a_trace_id_is_not_logged(self) -> None:
        t = FakeTransport(status(429, {"Retry-After": "2"}), ok(DETAIL))
        with LogCapture().active() as logs:
            make_client(t).traces.get(SENTINEL)  # a caller's slip: the key passed as an id
        self.assertIn("/v1/traces/{id}", logs.text())
        self.assert_clean(logs.text())


class AsyncTests(unittest.TestCase):
    def test_the_async_calls_match_the_sync_ones(self) -> None:
        async def run() -> None:
            t = FakeTransport(ok(PAGE), ok(DETAIL), ACCEPTED)
            async with AsyncClient(BASE_URL, Secret(SENTINEL), transport=t, sleep=FakeSleep()) as c:
                page = await c.traces.list(
                    limit=5, before="b1", since="2026-01-01T00:00:00Z", until="2026-02-01T00:00:00Z"
                )
                one = await c.traces.get(page.traces[0].trace_id)
                await c.feedback(one.trace_id, [FeedbackEvent("judge.disagree")])
                self.assert_reprs(repr(c.traces))
            self.assertEqual(
                query_of(t.calls[0].url),
                {"limit": ["5"], "before": ["b1"], "since": ["2026-01-01T00:00:00Z"], "until": ["2026-02-01T00:00:00Z"]},
            )
            self.assertEqual(t.calls[1].url, f"{BASE_URL}/v1/traces/{TRACE_ID}")
            self.assertEqual(t.calls[2].json(), {"trace_id": TRACE_ID, "events": [{"type": "judge.disagree"}]})

        asyncio.run(run())

    def assert_reprs(self, text: str) -> None:
        self.assertFalse(has_part(text), text)


if __name__ == "__main__":
    unittest.main()
