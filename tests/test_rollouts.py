"""Rollout outcomes, summary, export and managed rollouts: request shapes, headers, statuses and answers, checked
field by field against the API's OpenAPI contract (`OutcomeRequest`, `OutcomeStored`, `OutcomesDeleted`,
`RolloutSummary`, `RolloutExportLine`, `RolloutExportEnd`, `ManagedRolloutCreate`, `ManagedRollout`)."""
import asyncio
import dataclasses
import datetime as dt
import json
import unittest
import urllib.parse
from collections.abc import Callable
from typing import Any

import jevlin
from jevlin import (
    AsyncClient,
    Client,
    HttpResponse,
    ManagedRollout,
    OutcomesDeleted,
    OutcomeStored,
    RateLimited,
    RequestRefused,
    RolloutExportPage,
    RolloutSummary,
    Secret,
    SnapshotGuardError,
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
    RecorderGate,
    RecorderLimiter,
    fetch_body,
    make_client,
    ok,
    search_body,
    status,
)

HANDLE = "rh_" + "0123456789abcdef" * 2
STORED = {
    "stored": True,
    "question_id": "q1",
    "group_id": "g1",
    "rollout_id": "r1",
    "stored_at": "2026-01-02T03:04:05.123Z",
    "expires_at": "2026-02-01T03:04:05.123Z",
}
MANAGED = {
    "rollout_handle": HANDLE,
    "contract": "jevlin-env/0",
    "question_id": "q1",
    "group_id": "g1",
    "rollout_id": "r1",
    "arm": "dated",
    "search_provider": "keenable",
    "as_of": "2025-01-01T00:00:00Z",
    "budgets": {"max_searches": 3, "max_reads": 2},
    "state": "open",
    "created_at": "2026-01-02T03:04:05Z",
    "tool_deadline_at": "2026-01-02T04:04:05Z",
    "expires_at": "2026-02-01T03:04:05Z",
}
COUNTS = {
    "searches": 2, "dated": 2, "live": 0, "cache_hits": 1, "cost_micros": 8000, "pending": 0,
    "reads": 1, "dated_reads": 1, "live_reads": 0, "read_cost_micros": 0,
}  # fmt: skip
SUMMARY = {
    "rollouts": [{**COUNTS, "question_id": "q1", "rollout_id": "r1", "has_outcome": True, "reward": 1.0}],
    "questions": [{**COUNTS, "rollouts": 1, "question_id": "q1"}],
    "groups": [],
    "totals": {**COUNTS, "rollouts": 1},
    "next_cursor": "",
    "coverage": {},
    "run": {"key": {"id": "k1"}, "ledger": {"searches": 2, "reads": 1, "spend_micros": 8000, "cache_hits": 1, "since": None, "until": None}},
}  # fmt: skip
LINE = {"kind": "rollout", "question_id": "q1", "rollout_id": "r1", "has_outcome": True, "answer": "a", "outcome": "o", "reward": 1}
END = {"kind": "end", "rollouts": 1, "next_cursor": "c2"}


def ndjson(*lines: object, code: int = 200) -> HttpResponse:
    return HttpResponse(status=code, body=b"\n".join(json.dumps(x).encode() for x in lines) + b"\n", seconds=0.01)


def query_of(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)


class OutcomeTests(unittest.TestCase):
    def test_put_outcome_sends_exactly_the_spec_fields(self) -> None:
        t = FakeTransport(ok(STORED))
        client = make_client(t)
        got = client.rollouts.put_outcome(
            question_id="q1", rollout_id="r1", group_id="g1", answer={"p": 0.7}, outcome=None,
            reward=0.5, resolved_at=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        )  # fmt: skip
        call = t.calls[0]
        self.assertEqual((call.method, call.url), ("POST", BASE_URL + "/v1/rollouts/outcome"))
        self.assertEqual(
            call.json(),
            {"question_id": "q1", "rollout_id": "r1", "group_id": "g1", "answer": {"p": 0.7}, "outcome": None,
             "reward": 0.5, "resolved_at": "2026-01-01T00:00:00Z"},
        )  # fmt: skip
        self.assertNotIn("Jevlin-Rollout", call.headers)
        self.assertTrue(got.stored)
        self.assertEqual((got.question_id, got.group_id, got.rollout_id), ("q1", "g1", "r1"))
        self.assertEqual((got.stored_at, got.expires_at), (STORED["stored_at"], STORED["expires_at"]))

    def test_optional_fields_are_left_out_and_null_answer_is_kept(self) -> None:
        t = FakeTransport(ok(STORED))
        make_client(t).rollouts.put_outcome(question_id="q1", rollout_id="r1", answer=None, outcome=None)
        self.assertEqual(t.calls[0].json(), {"question_id": "q1", "rollout_id": "r1", "answer": None, "outcome": None})

    def test_bad_input_is_refused_before_anything_is_sent(self) -> None:
        t = FakeTransport()
        r = make_client(t).rollouts
        ok_args: dict[str, Any] = {"question_id": "q1", "rollout_id": "r1", "answer": 1, "outcome": 2}
        for patch in (
            {"question_id": "has space"}, {"rollout_id": ""}, {"group_id": "x" * 129},
            {"answer": "x" * 16400}, {"outcome": float("nan")}, {"reward": float("inf")}, {"reward": True},
            {"reward": "1"}, {"resolved_at": "2026-01-01T00:00:00"}, {"resolved_at": dt.datetime(2300, 1, 1, tzinfo=dt.UTC)},
            {"rollout_handle": "rh_short"}, {"tool_id": "t1"},
        ):  # fmt: skip
            with self.subTest(patch=list(patch)), self.assertRaises(ValueError):
                r.put_outcome(**{**ok_args, **patch})
        self.assertEqual(t.calls, [])

    def test_a_sixteen_kib_answer_is_accepted_and_the_next_byte_is_not(self) -> None:
        t = FakeTransport(ok(STORED))
        r = make_client(t).rollouts
        r.put_outcome(question_id="q1", rollout_id="r1", answer="x" * (16384 - 2), outcome=1)
        with self.assertRaises(ValueError):
            r.put_outcome(question_id="q1", rollout_id="r1", answer="x" * (16384 - 1), outcome=1)

    def test_non_ascii_documents_get_their_full_16_kib_as_utf8(self) -> None:
        at_limit = "\u00e9" * 8191  # 8191 two-byte characters and two quotes: 16384 bytes
        t = FakeTransport(ok(STORED))
        r = make_client(t).rollouts
        r.put_outcome(question_id="q1", rollout_id="r1", answer=at_limit, outcome=at_limit)
        body = t.calls[0].body
        assert body is not None
        sent = ('"' + at_limit + '"').encode("utf-8")
        self.assertEqual(len(sent), 16 * 1024)
        self.assertIn(b'"answer":' + sent + b',"outcome":' + sent + b"}", body)
        for name, over in (("one byte over", at_limit + "a"), ("one character over", "\u00e9" * 8192)):
            for field in ("answer", "outcome"):
                args: dict[str, Any] = {"question_id": "q1", "rollout_id": "r1", "answer": 1, "outcome": 2, field: over}
                with self.subTest(name, field=field), self.assertRaises(ValueError):
                    r.put_outcome(**args)
        self.assertEqual(len(t.calls), 1)

    def test_a_lone_surrogate_is_refused_without_repeating_anything(self) -> None:
        t = FakeTransport()
        for value in ("marker \ud800", {"marker \udfff": 1}):
            with self.subTest(value=ascii(value)), self.assertRaises(ValueError) as cm:
                make_client(t).rollouts.put_outcome(question_id="q1", rollout_id="r1", answer=value, outcome=1)
            self.assertEqual(str(cm.exception), "answer holds a lone surrogate")
            self.assertIsNone(cm.exception.__context__)
        self.assertEqual(t.calls, [])

    def test_only_the_outcome_body_goes_as_utf8(self) -> None:
        t = FakeTransport(ok(search_body(as_of=None)))
        make_client(t).search("\u00e9")
        self.assertEqual(t.calls[0].body, b'{"query":"\\u00e9"}')

    def test_managed_close_sends_the_handle_and_tool_id_headers(self) -> None:
        t = FakeTransport(ok(STORED))
        make_client(t).rollouts.put_outcome(
            question_id="q1", rollout_id="r1", answer=1, outcome=2, rollout_handle=HANDLE, tool_id="t:1"
        )
        self.assertEqual(t.calls[0].headers["Jevlin-Rollout"], HANDLE)
        self.assertEqual(t.calls[0].headers["Jevlin-Tool-Id"], "t:1")

    def test_delete_selectors_are_the_three_the_spec_names(self) -> None:
        t = FakeTransport(ok({"deleted": 1, "question_id": "q1", "rollout_id": "r1"}), ok({"deleted": 3, "question_id": "q1"}), ok({"deleted": 0, "group_id": "g"}))
        r = make_client(t).rollouts
        one = r.delete_outcomes(question_id="q1", rollout_id="r1")
        r.delete_outcomes(question_id="q1")
        grp = r.delete_outcomes(group_id="g")
        self.assertEqual([c.method for c in t.calls], ["DELETE"] * 3)
        self.assertEqual([c.body for c in t.calls], [None] * 3)
        self.assertEqual(query_of(t.calls[0].url), {"question_id": ["q1"], "rollout_id": ["r1"]})
        self.assertEqual(query_of(t.calls[1].url), {"question_id": ["q1"]})
        self.assertEqual(query_of(t.calls[2].url), {"group_id": ["g"]})
        self.assertEqual((one.deleted, one.rollout_id, grp.group_id), (1, "r1", "g"))

    def test_any_other_selector_is_a_value_error(self) -> None:
        t = FakeTransport()
        r = make_client(t).rollouts
        for kw in ({}, {"rollout_id": "r1"}, {"group_id": "g", "question_id": "q"}, {"group_id": "g", "rollout_id": "r"}, {"question_id": "a b"}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                r.delete_outcomes(**kw)
        self.assertEqual(t.calls, [])

    def test_spec_error_codes_arrive_on_the_error(self) -> None:
        for code, name in ((400, "outcome_invalid"), (403, "rollouts_require_retention"), (503, "rollouts_unavailable")):
            t = FakeTransport(status(code, None, name), status(code, None, name))
            with self.subTest(code=code), self.assertRaises(Exception) as cm:
                make_client(t).rollouts.put_outcome(question_id="q1", rollout_id="r1", answer=1, outcome=2)
            self.assertEqual((getattr(cm.exception, "status", None), getattr(cm.exception, "code", None)), (code, name))

    def test_a_daily_quota_429_waits_retry_after_then_retries(self) -> None:
        sleep = FakeSleep()
        t = FakeTransport(status(429, {"Retry-After": "7"}, "outcome_quota_exceeded"), ok(STORED))
        got = make_client(t, sleep=sleep).rollouts.put_outcome(question_id="q1", rollout_id="r1", answer=1, outcome=2)
        self.assertTrue(got.stored)
        self.assertEqual(len(t.calls), 2)
        self.assertEqual(sleep.calls, [7.0])


class ReadTests(unittest.TestCase):
    def test_summary_query_and_answer(self) -> None:
        t = FakeTransport(ok(SUMMARY))
        got = make_client(t).rollouts.summary(
            question_id="q1", since=dt.datetime(2026, 1, 1, tzinfo=dt.UTC), until="2026-02-01T00:00:00Z",
            cursor="abc", limit=50, run_key="k1",
        )  # fmt: skip
        call = t.calls[0]
        self.assertEqual((call.method, call.body), ("GET", None))
        self.assertTrue(call.url.startswith(BASE_URL + "/v1/rollouts/summary?"))
        self.assertEqual(
            query_of(call.url),
            {"question_id": ["q1"], "since": ["2026-01-01T00:00:00Z"], "until": ["2026-02-01T00:00:00Z"],
             "cursor": ["abc"], "limit": ["50"], "run_key": ["k1"]},
        )  # fmt: skip
        self.assertEqual(got.totals["searches"], 2)
        self.assertEqual(got.rollouts[0]["reward"], 1.0)
        self.assertEqual(got.run["ledger"]["reads"], 1)  # type: ignore[index]
        self.assertEqual(got.next_cursor, "")

    def test_summary_refuses_what_the_spec_refuses(self) -> None:
        t = FakeTransport()
        r = make_client(t).rollouts
        for kw in (
            {"run_key": "k1", "group_id": "g"}, {"run_key": "k1", "view": "managed"}, {"run_key": ""},
            {"limit": 1001}, {"limit": 0}, {"view": "other"}, {"rollout_handle": HANDLE},
            {"view": "managed", "rollout_handle": "rh_x"}, {"since": "2026-01-01"},
        ):  # fmt: skip
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                r.summary(**kw)
        self.assertEqual(t.calls, [])

    def test_summary_managed_view_takes_a_handle(self) -> None:
        t = FakeTransport(ok(SUMMARY))
        make_client(t).rollouts.summary(view="managed", rollout_handle=HANDLE)
        self.assertEqual(query_of(t.calls[0].url), {"view": ["managed"], "rollout_handle": [HANDLE]})

    def test_export_reads_ndjson_lines_in_order_with_the_end_line(self) -> None:
        unknown = {"kind": "future", "x": 1}
        t = FakeTransport(ndjson(LINE, unknown, END))
        page = make_client(t).rollouts.export(rollout_id="r1", question_id="q1", limit=100)
        self.assertEqual(query_of(t.calls[0].url), {"rollout_id": ["r1"], "question_id": ["q1"], "limit": ["100"]})
        self.assertEqual(list(page.lines), [LINE])
        self.assertEqual(list(page.other_lines), [unknown])
        self.assertEqual(page.end, END)
        self.assertEqual(page.next_cursor, "c2")

    def test_export_limit_is_at_most_100(self) -> None:
        t = FakeTransport()
        with self.assertRaises(ValueError):
            make_client(t).rollouts.export(limit=101)
        self.assertEqual(t.calls, [])

    def test_an_unreadable_line_is_refused_unless_the_end_line_says_the_page_failed(self) -> None:
        whole, cut = json.dumps(LINE).encode(), json.dumps(LINE).encode()[:25]
        for name, lines in (
            ("no end error", [whole, cut, json.dumps(END).encode()]),
            ("unreadable last line", [json.dumps({**END, "error": {"code": "x"}}).encode(), cut]),
            ("error null", [cut, json.dumps({**END, "error": None}).encode()]),
            ("error on another kind", [cut, b'{"kind":"rollout","error":{}}']),
            ("no end line", [whole, cut]),
            ("an error after the end line", [cut, json.dumps(END).encode(), b'{"kind":"rollout","error":{}}']),
            ("a cut line before a whole one", [whole, cut, whole, json.dumps({**END, "error": {"code": "x"}}).encode()]),
            ("two cut lines", [whole, cut, cut, json.dumps({**END, "error": {"code": "x"}}).encode()]),
            ("an error that is no object", [whole, cut, json.dumps({**END, "error": False}).encode()]),
        ):
            t = FakeTransport(HttpResponse(status=200, body=b"\n".join(lines) + b"\n"))
            with self.subTest(name), self.assertRaises(UnexpectedResponse):
                make_client(t).rollouts.export()

    def test_a_failed_page_keeps_its_whole_lines_and_its_cursor(self) -> None:
        # the contract's shape: a whole line, the line the failure cut, then the end line with `error`
        end = {**END, "error": {"code": "rollouts_store_failed", "message": "synthetic"}}
        body = b"\n".join([json.dumps(LINE).encode(), json.dumps(LINE).encode()[:25], json.dumps(end).encode()]) + b"\n"
        page = make_client(FakeTransport(HttpResponse(status=200, body=body))).rollouts.export()
        self.assertEqual((list(page.lines), list(page.other_lines)), ([LINE], []))
        self.assertEqual((page.end, page.next_cursor), (end, "c2"))

    def test_a_page_without_an_end_line_is_not_the_last_page(self) -> None:
        for name, body in (
            ("empty", b""),
            ("whole lines", json.dumps(LINE).encode() + b"\n"),
            ("one object", b'{"detail":"synthetic"}'),
        ):
            t = FakeTransport(HttpResponse(status=200, body=body, headers={"x-request-id": "req-7"}))
            with self.subTest(name), self.assertRaises(UnexpectedResponse) as cm:
                make_client(t).rollouts.export(cursor="c1")
            self.assertEqual((cm.exception.status, cm.exception.request_id), (200, "req-7"))
            self.assertIn("cut short", str(cm.exception))
            self.assertIn("same cursor with a smaller limit", str(cm.exception))
            self.assertEqual(len(t.calls), 1)

    def test_a_page_that_failed_before_a_whole_rollout_is_not_the_last_page(self) -> None:
        # its next_cursor is the one it was asked with: empty on a first page, which a caller reads as the end
        cut, future = json.dumps(LINE).encode()[:25], b'{"kind":"future"}'
        for asked, before in ((None, [cut]), (None, []), ("c5", [cut]), (None, [future, cut])):
            end = {**END, "rollouts": 0, "next_cursor": asked or "", "error": {"code": "rollouts_store_failed"}}
            body = b"\n".join([*before, json.dumps(end).encode()]) + b"\n"
            t = FakeTransport(HttpResponse(status=200, body=body, headers={"x-request-id": "req-9"}))
            with self.subTest(asked=asked, before=before), self.assertRaises(UnexpectedResponse) as cm:
                make_client(t).rollouts.export(cursor=asked)
            self.assertEqual((cm.exception.status, cm.exception.request_id), (200, "req-9"))
            self.assertIn("failed before a whole rollout", str(cm.exception))
            self.assertEqual(len(t.calls), 1)
        # an error of another shape is a failure too
        t = FakeTransport(ndjson({**END, "rollouts": 0, "next_cursor": "", "error": "synthetic"}))
        with self.assertRaises(UnexpectedResponse):
            make_client(t).rollouts.export()
        # a page with nothing to export and no failure is the last page
        t = FakeTransport(ndjson({**END, "rollouts": 0, "next_cursor": ""}))
        self.assertEqual((make_client(t).rollouts.export().lines, t.calls != []), ((), True))

    def test_the_last_end_line_is_the_pages(self) -> None:
        t = FakeTransport(ndjson({**END, "next_cursor": "early"}, END))
        self.assertEqual(make_client(t).rollouts.export().next_cursor, "c2")

    def test_an_export_error_is_still_one_json_object(self) -> None:
        t = FakeTransport(status(403, None, "rollouts_require_retention"))
        with self.assertRaises(Exception) as cm:
            make_client(t).rollouts.export()
        self.assertEqual(getattr(cm.exception, "code", None), "rollouts_require_retention")

    def test_the_active_key_is_scrubbed_from_every_line(self) -> None:
        long_key = "sr-" + "k" * 30
        line = {**LINE, "answer": f"leak {long_key}"}
        t = FakeTransport(ndjson(line, END))
        client = Client(BASE_URL, Secret(long_key), transport=t, sleep=FakeSleep())
        page = client.rollouts.export()
        self.assertNotIn(long_key, json.dumps(page.lines[0]))


class ManagedTests(unittest.TestCase):
    def test_create_sends_the_contract_body_and_reads_201_and_200(self) -> None:
        t = FakeTransport(
            HttpResponse(status=201, body=json.dumps(MANAGED).encode()),
            HttpResponse(status=200, body=json.dumps({**MANAGED, "state": "closing"}).encode()),
        )
        r = make_client(t).rollouts
        args: dict[str, Any] = {"question_id": "q1", "group_id": "g1", "rollout_id": "r1", "arm": "dated",
                                "as_of": "2025-01-01T00:00:00Z", "max_searches": 3, "max_reads": 2}  # fmt: skip
        first = r.create_managed(**args)
        again = r.create_managed(**args)
        self.assertEqual((t.calls[0].method, t.calls[0].url), ("POST", BASE_URL + "/v1/rollouts"))
        self.assertEqual(
            t.calls[0].json(),
            {"contract": "jevlin-env/0", "question_id": "q1", "group_id": "g1", "rollout_id": "r1", "arm": "dated",
             "as_of": "2025-01-01T00:00:00Z", "budgets": {"max_searches": 3, "max_reads": 2}},
        )  # fmt: skip
        self.assertTrue(first.created)
        self.assertFalse(again.created)
        self.assertEqual((first.rollout_handle, first.state, first.max_searches, first.max_reads), (HANDLE, "open", 3, 2))
        self.assertEqual(again.state, "closing")
        self.assertEqual((first.tool_deadline_at, first.expires_at), (MANAGED["tool_deadline_at"], MANAGED["expires_at"]))

    def test_search_provider_is_sent_when_given_and_left_out_when_not(self) -> None:
        t = FakeTransport(
            HttpResponse(status=201, body=json.dumps(MANAGED).encode()),
            HttpResponse(status=201, body=json.dumps({**MANAGED, "search_provider": "perplexity-search"}).encode()),
        )
        r = make_client(t).rollouts
        base: dict[str, Any] = {"question_id": "q", "rollout_id": "r", "arm": "a", "as_of": "2025-01-01T00:00:00Z",
                                "max_searches": 1, "max_reads": 1}  # fmt: skip
        named = r.create_managed(**base, search_provider="keenable")
        left_out = r.create_managed(**base)
        self.assertEqual(t.calls[0].json()["search_provider"], "keenable")
        self.assertNotIn("search_provider", t.calls[1].json())
        self.assertEqual(named.search_provider, "keenable")
        self.assertEqual(left_out.search_provider, "perplexity-search")

    def test_search_provider_is_one_of_the_two_and_a_missing_answer_is_none(self) -> None:
        t = FakeTransport(HttpResponse(status=201, body=json.dumps({k: v for k, v in MANAGED.items() if k != "search_provider"}).encode()))
        r = make_client(t).rollouts
        base: dict[str, Any] = {"question_id": "q", "rollout_id": "r", "arm": "a", "as_of": "2025-01-01T00:00:00Z",
                                "max_searches": 1, "max_reads": 1}  # fmt: skip
        for bad in ("exa", "", "Keenable", 1):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                r.create_managed(**base, search_provider=bad)  # type: ignore[arg-type]
        self.assertEqual(len(t.calls), 0)
        self.assertIsNone(r.create_managed(**base).search_provider)

    def test_budget_bounds_are_the_specs(self) -> None:
        t = FakeTransport(HttpResponse(status=201, body=json.dumps(MANAGED).encode()))
        r = make_client(t).rollouts
        base: dict[str, Any] = {"question_id": "q", "rollout_id": "r", "arm": "a", "as_of": "2025-01-01T00:00:00Z"}
        r.create_managed(**base, max_searches=5, max_reads=3)
        for ms, mr in ((6, 0), (0, 4), (-1, 0), (True, 0)):
            with self.subTest(ms=ms, mr=mr), self.assertRaises(ValueError):
                r.create_managed(**base, max_searches=ms, max_reads=mr)
        with self.assertRaises(ValueError):
            r.create_managed(**{**base, "arm": ""}, max_searches=1, max_reads=1)
        self.assertEqual(len(t.calls), 1)

    def test_delete_sends_the_handle_and_takes_204(self) -> None:
        t = FakeTransport(HttpResponse(status=204, body=b""), HttpResponse(status=200, body=b"{}"))
        r = make_client(t).rollouts
        r.delete_managed(HANDLE)
        self.assertEqual((t.calls[0].method, t.calls[0].url, t.calls[0].body), ("DELETE", BASE_URL + "/v1/rollouts", None))
        self.assertEqual(t.calls[0].headers["Jevlin-Rollout"], HANDLE)
        with self.assertRaises(UnexpectedResponse):  # 200 is not the contract's answer to a delete
            r.delete_managed(HANDLE)
        with self.assertRaises(ValueError):
            r.delete_managed("rh_nope")

    def test_search_and_fetch_carry_the_managed_headers(self) -> None:
        t = FakeTransport(ok(search_body()))
        make_client(t).search("a query", rollout_handle=HANDLE, tool_id="s1")
        self.assertEqual((t.calls[0].headers["Jevlin-Rollout"], t.calls[0].headers["Jevlin-Tool-Id"]), (HANDLE, "s1"))
        self.assertNotIn("rollout_handle", t.calls[0].json())
        with self.assertRaises(ValueError):
            make_client(FakeTransport()).search("q", tool_id="s1")

    def test_an_undecorated_search_sends_no_managed_headers(self) -> None:
        t = FakeTransport(ok(search_body()))
        make_client(t).search("a query")
        self.assertNotIn("Jevlin-Rollout", t.calls[0].headers)
        self.assertNotIn("Jevlin-Tool-Id", t.calls[0].headers)


class ManagedCallTests(unittest.TestCase):
    """A managed rollout's search and read (reference 7.4): the headers, the body, and every check a dated call has."""

    AS_OF = CUTOFF

    def calls(self, client: Client) -> None:
        client.search(
            "an invented query", as_of=self.AS_OF, providers=["perplexity-search"], tier="balanced", max_results=10,
            rollout={"question_id": "q1", "rollout_id": "r1"}, rollout_handle=HANDLE, tool_id="s1",
        )  # fmt: skip
        client.fetch(["https://example.com/a"], as_of=self.AS_OF, max_chars=6000, rollout_handle=HANDLE, tool_id="r:1")

    def test_the_headers_and_the_contracts_bodies(self) -> None:
        t = FakeTransport(ok(search_body()), ok(fetch_body()))
        self.calls(make_client(t))
        self.assertEqual(
            [(c.headers["Jevlin-Rollout"], c.headers["Jevlin-Tool-Id"]) for c in t.calls],
            [(HANDLE, "s1"), (HANDLE, "r:1")],
        )
        self.assertEqual(
            t.calls[0].json(),
            {"query": "an invented query", "as_of": CUTOFF, "providers": ["perplexity-search"], "tier": "balanced",
             "max_results": 10, "rollout": {"question_id": "q1", "rollout_id": "r1"}},
        )  # fmt: skip
        self.assertEqual(
            t.calls[1].json(), {"pages": [{"url": "https://example.com/a"}], "max_chars": 6000, "as_of": CUTOFF}
        )

    def test_the_limiter_and_the_gate_see_both(self) -> None:
        limiter, gate = RecorderLimiter(), RecorderGate()
        self.calls(make_client(FakeTransport(ok(search_body()), ok(fetch_body())), limiter=limiter, gate=gate))
        self.assertEqual(limiter.events, ["enter:search", "exit:search", "enter:read", "exit:read"])
        self.assertEqual(gate.before_kinds, ["search", "read"])
        self.assertEqual(len(gate.records), 2)

    def test_the_date_guard_checks_both_answers(self) -> None:
        later = "2026-04-01T00:00:00Z"
        for name, answer in (("search", search_body(as_of=later)), ("fetch", fetch_body(as_of=later))):
            client = make_client(FakeTransport(ok(answer)))
            with self.subTest(name), self.assertRaises(SnapshotGuardError):
                if name == "search":
                    client.search("q", as_of=CUTOFF, rollout_handle=HANDLE, tool_id="s1")
                else:
                    client.fetch(["https://example.com/a"], as_of=CUTOFF, rollout_handle=HANDLE, tool_id="r1")

    def test_a_callers_guard_still_checks_a_managed_search(self) -> None:
        guard = DatedGuard(CUTOFF, allowed_providers=("keenable",))  # the answer is from another provider
        client = make_client(FakeTransport(ok(search_body())))
        with self.assertRaises(SnapshotGuardError):
            client.search("q", guard=guard, rollout_handle=HANDLE, tool_id="s1")

    def test_a_callers_guard_still_checks_a_managed_fetch(self) -> None:
        for readers, passes in ((("a-reader-nobody-is",), False), (None, True)):
            guard = DatedGuard(CUTOFF, read_providers=readers)
            client = make_client(FakeTransport(ok(fetch_body())))
            with self.subTest(readers=readers):
                if passes:
                    client.fetch(["https://example.com/a"], guard=guard, rollout_handle=HANDLE, tool_id="r1")
                    continue
                with self.assertRaises(SnapshotGuardError):
                    client.fetch(["https://example.com/a"], guard=guard, rollout_handle=HANDLE, tool_id="r1")

    def test_a_close_needs_the_handle_alone(self) -> None:
        t = FakeTransport(ok(STORED))
        make_client(t).rollouts.put_outcome(question_id="q", rollout_id="r", answer="a", outcome="a", rollout_handle=HANDLE)
        sent = {k.lower() for k in t.calls[0].headers}
        self.assertIn("jevlin-rollout", sent)
        self.assertNotIn("jevlin-tool-id", sent)

    def test_a_handle_and_a_tool_id_go_together_and_are_well_formed(self) -> None:
        t = FakeTransport()
        client = make_client(t)
        cases: tuple[dict[str, Any], ...] = (
            {"rollout_handle": HANDLE}, {"tool_id": "s1"}, {"rollout_handle": HANDLE, "tool_id": "has space"},
            {"rollout_handle": HANDLE, "tool_id": "x" * 129}, {"rollout_handle": HANDLE, "tool_id": ""},
            {"rollout_handle": "rh_abc", "tool_id": "s1"},
        )  # fmt: skip
        for kw in cases:
            with self.subTest(kw=kw, call="search"), self.assertRaises(ValueError):
                client.search("q", **kw)
            with self.subTest(kw=kw, call="fetch"), self.assertRaises(ValueError):
                client.fetch(["https://example.com/a"], **kw)
        self.assertEqual(t.calls, [])

    def test_an_answer_without_a_handle_is_refused(self) -> None:
        for name, value in (("absent", None), ("empty", ""), ("number", 5)):
            answer = {**MANAGED, "rollout_handle": value}
            t = FakeTransport(HttpResponse(status=201, body=json.dumps(answer).encode(), headers={"x-request-id": "req-8"}))
            with self.subTest(name), self.assertRaises(UnexpectedResponse) as cm:
                make_client(t).rollouts.create_managed(
                    question_id="q", rollout_id="r", arm="a", as_of=CUTOFF, max_searches=1, max_reads=1
                )
            self.assertEqual((cm.exception.status, cm.exception.request_id), (201, "req-8"))


class ResultTests(unittest.TestCase):
    """Every field of the results, from the contract's shapes."""

    def test_an_outcome_stored_and_a_managed_close(self) -> None:
        close = {**STORED, "rollout_handle": HANDLE, "state": "closing", "record_complete": False}
        t = FakeTransport(ok(STORED), ok(close), ok({**STORED, "stored": "yes", "record_complete": 1}))
        r = make_client(t).rollouts
        args: dict[str, Any] = {"question_id": "q1", "rollout_id": "r1", "answer": 1, "outcome": 2}
        plain, closed, odd = r.put_outcome(**args), r.put_outcome(**args), r.put_outcome(**args)
        self.assertEqual((plain.rollout_handle, plain.state, plain.record_complete), (None, None, None))
        self.assertEqual((closed.rollout_handle, closed.state, closed.record_complete), (HANDLE, "closing", False))
        self.assertEqual((odd.stored, odd.record_complete), (False, None))

    def test_a_managed_rollout_has_every_field_and_is_frozen(self) -> None:
        got = ManagedRollout.from_wire(MANAGED, created=True)
        for name in (
            "rollout_handle", "contract", "question_id", "group_id", "rollout_id", "arm", "search_provider", "as_of",
            "state", "created_at", "tool_deadline_at", "expires_at",
        ):  # fmt: skip
            with self.subTest(name):
                self.assertEqual(getattr(got, name), MANAGED[name])
        with self.assertRaises(dataclasses.FrozenInstanceError):
            got.state = "closed"  # type: ignore[misc]
        for cls in (OutcomeStored, OutcomesDeleted, RolloutSummary, RolloutExportPage):
            with self.subTest(cls.__name__):
                self.assertTrue(getattr(cls, "__dataclass_params__").frozen)

    def test_a_summarys_parts_and_a_deletes_selector(self) -> None:
        wire = {**SUMMARY, "groups": [{"question_id": "q1", "group_id": "g1"}], "coverage": {"searches_retained": 1}}
        t = FakeTransport(ok(wire), ok({"deleted": 1, "question_id": "q1"}))
        r = make_client(t).rollouts
        summary = r.summary()
        self.assertEqual((list(summary.questions), list(summary.groups)), (wire["questions"], wire["groups"]))
        self.assertEqual(summary.coverage, {"searches_retained": 1})
        self.assertEqual(r.delete_outcomes(question_id="q1").question_id, "q1")

    def test_every_result_carries_the_request_id(self) -> None:
        head = {"x-request-id": "req-42"}
        managed = HttpResponse(status=201, body=json.dumps(MANAGED).encode(), headers=head)
        export = HttpResponse(status=200, body=json.dumps(END).encode(), headers=head)
        calls: tuple[tuple[str, HttpResponse, Callable[[Client], Any]], ...] = (
            ("put_outcome", ok(STORED, head), lambda c: c.rollouts.put_outcome(question_id="q", rollout_id="r", answer=1, outcome=1)),
            ("delete_outcomes", ok({"deleted": 0}, head), lambda c: c.rollouts.delete_outcomes(group_id="g")),
            ("summary", ok(SUMMARY, head), lambda c: c.rollouts.summary()),
            ("export", export, lambda c: c.rollouts.export()),
            ("create_managed", managed, lambda c: c.rollouts.create_managed(question_id="q", rollout_id="r", arm="a", as_of=CUTOFF, max_searches=1, max_reads=1)),
            ("traces.list", ok({}, head), lambda c: c.traces.list()),
            ("traces.get", ok({}, head), lambda c: c.traces.get("abc")),
            ("account", ok({}, head), lambda c: c.account()),
            ("limits.get", ok({}, head), lambda c: c.limits.get()),
            ("limits.set", ok({}, head), lambda c: c.limits.set(daily_micros=1)),
            ("fast_sets", ok({}, head), lambda c: c.fast_sets()),
        )  # fmt: skip
        for name, answer, call in calls:
            with self.subTest(name):
                self.assertEqual(call(make_client(FakeTransport(answer))).request_id, "req-42")

    def test_the_public_names_are_exported(self) -> None:
        for name in (
            "Rollouts", "OutcomeStored", "OutcomesDeleted", "RolloutSummary", "RolloutExportPage", "ManagedRollout",
            "SearchProvider", "Traces", "TracePage", "TraceSummary", "Trace", "FeedbackEvent", "FeedbackType",
            "Account", "Limits", "LimitsState", "FastSets", "FastSet",
        ):  # fmt: skip
            with self.subTest(name):
                self.assertIn(name, jevlin.__all__)
                self.assertTrue(hasattr(jevlin, name))

    def test_the_run_keys_secret_is_never_in_a_summary(self) -> None:
        secret = "run-secret-0123456789abcdefgh"  # not a key shape
        run = {"key": {"id": "k1", "key": secret, "label": "l " + secret.upper()}, "ledger": {}}
        t = FakeTransport(ok({**SUMMARY, "run": run, "later": [secret]}, {"x-request-id": secret}))
        got = make_client(t).rollouts.summary(run_key="k1")
        assert got.run is not None
        self.assertEqual(got.run["key"], {"id": "k1", "label": "l <redacted>"})
        self.assertNotIn(secret, repr(got).lower())
        self.assertNotIn(secret, repr(got.raw).lower())
        self.assertIsNone(got.request_id)


class SpendFreeTests(unittest.TestCase):
    def test_the_rollout_routes_take_no_slot_and_no_gate(self) -> None:
        limiter = RecorderLimiter()
        t = FakeTransport(ok(STORED), ok(SUMMARY), ndjson(END), ok({"deleted": 0, "group_id": "g"}))
        client = make_client(t, gate=RunBudget(max_searches=0, max_reads=0), limiter=limiter)
        client.rollouts.put_outcome(question_id="q", rollout_id="r", answer=1, outcome=1)
        client.rollouts.summary()
        client.rollouts.export()
        client.rollouts.delete_outcomes(group_id="g")
        self.assertEqual(limiter.events, [])

    def test_the_seam_refuses_what_a_rollout_route_does_not_take(self) -> None:
        client = make_client(FakeTransport())
        for kw in ({"kind": "search"}, {"success": 202}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                client._send("GET", "/v1/rollouts/summary", None, **kw)
        with self.assertRaises(ValueError):
            client._send("PUT", "/v1/rollouts/outcome", None)
        with self.assertRaises(ValueError):
            client._send("GET", "/v1/rollouts/summary", {"a": 1})
        with self.assertRaises(ValueError):
            client._send("GET", "/v1/rollouts/outcome", None, ndjson=True)
        with self.assertRaises(ValueError):
            client._send("GET", "/v1/rollouts/summary", None, headers={"X-Other": "1"})
        with self.assertRaises(ValueError):
            client._send("POST", "/v1/search", {"query": "q"}, query={"a": "b"})

    def test_the_seam_keeps_each_special_case_to_its_route(self) -> None:
        t = FakeTransport()
        client = make_client(t)
        cases: tuple[tuple[str, str, dict[str, Any]], ...] = (
            ("GET", "/v1/rollouts/summary", {"guard": DatedGuard(CUTOFF)}),
            ("GET", "/v1/traces", {"ndjson": True}),
            ("DELETE", "/v1/rollouts/outcome", {"success": 204}),
            ("POST", "/v1/rollouts/outcome", {"success": 201, "also_ok": frozenset({200})}),
            ("POST", "/v1/rollouts", {"success": 201, "also_ok": frozenset({202})}),
        )
        for method, path, kw in cases:
            with self.subTest(path=path, kw=list(kw)), self.assertRaises(ValueError):
                client._send(method, path, None, **kw)
        self.assertEqual(t.calls, [])

    def test_a_refused_value_is_refused_before_it_is_sent(self) -> None:
        t = FakeTransport()
        r = make_client(t).rollouts
        managed: dict[str, Any] = {"question_id": "q", "rollout_id": "r", "arm": "a", "as_of": CUTOFF,
                                   "max_searches": 1, "max_reads": 1}  # fmt: skip
        outcome: dict[str, Any] = {"question_id": "q", "rollout_id": "r", "answer": 1, "outcome": 1}
        cases: tuple[tuple[str, Callable[[], object]], ...] = (
            ("reward -inf", lambda: r.put_outcome(**outcome, reward=float("-inf"))),
            ("resolved_at before 1900", lambda: r.put_outcome(**outcome, resolved_at="1899-12-31T00:00:00Z")),
            ("export rollout_id", lambda: r.export(rollout_id="has space")),
            ("create group_id", lambda: r.create_managed(**managed, group_id="has space")),
            ("create question_id", lambda: r.create_managed(**{**managed, "question_id": "has space"})),
            ("create rollout_id", lambda: r.create_managed(**{**managed, "rollout_id": ""})),
            ("create naive as_of", lambda: r.create_managed(**{**managed, "as_of": dt.datetime(2026, 1, 1)})),
            ("short handle", lambda: r.delete_managed("rh_" + "0" * 31)),
            ("long handle", lambda: r.delete_managed("rh_" + "0" * 33)),
        )
        for name, call in cases:
            with self.subTest(name), self.assertRaises(ValueError):
                call()
        with self.assertRaisesRegex(ValueError, "reward must be a finite number"):  # not the JSON encoder's refusal
            r.put_outcome(**outcome, reward=float("-inf"))
        with self.assertRaises(ValueError):
            r.summary(cursor="")
        self.assertEqual(t.calls, [])

    def test_a_create_sends_its_cutoff_in_utc(self) -> None:
        t = FakeTransport(HttpResponse(status=201, body=json.dumps(MANAGED).encode()))
        make_client(t).rollouts.create_managed(
            question_id="q", rollout_id="r", arm="a", as_of="2025-01-01T02:00:00+02:00", max_searches=1, max_reads=1
        )
        self.assertEqual(t.calls[0].json()["as_of"], "2025-01-01T00:00:00Z")

    def test_the_key_never_reaches_a_repr(self) -> None:
        r = make_client(FakeTransport()).rollouts
        self.assertNotIn(SENTINEL, repr(r))


class AsyncTests(unittest.TestCase):
    def test_the_async_calls_match_the_sync_ones(self) -> None:
        async def run() -> None:
            t = FakeTransport(
                ok(STORED), ok({"deleted": 2, "question_id": "q"}), ok(SUMMARY), ndjson(LINE, END),
                HttpResponse(status=201, body=json.dumps(MANAGED).encode()), HttpResponse(status=204, body=b""),
            )  # fmt: skip
            async with AsyncClient(BASE_URL, Secret(SENTINEL), transport=t, sleep=FakeSleep()) as c:
                stored = await c.rollouts.put_outcome(question_id="q1", rollout_id="r1", answer=1, outcome=2)
                deleted = await c.rollouts.delete_outcomes(question_id="q")
                summary = await c.rollouts.summary(run_key="k1")
                page = await c.rollouts.export()
                m = await c.rollouts.create_managed(
                    question_id="q1", rollout_id="r1", arm="a", as_of="2025-01-01T00:00:00Z", max_searches=1, max_reads=1,
                    search_provider="keenable",
                )
                await c.rollouts.delete_managed(m.rollout_handle)
            self.assertEqual(m.search_provider, "keenable")
            self.assertTrue(stored.stored)
            self.assertEqual(deleted.deleted, 2)
            self.assertEqual(summary.totals["reads"], 1)
            self.assertEqual(page.next_cursor, "c2")
            self.assertEqual(t.calls[-1].headers["Jevlin-Rollout"], HANDLE)
            self.assertEqual(t.calls[-2].json()["search_provider"], "keenable")

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
