"""ToolSet: the mode table, the definitions, every observation shape and message, the budget, the
error-to-observation table, the same-day filter rows, the arguments, and the rollout tag."""
import datetime as dt
import json
import pathlib
import re
import threading
import unittest
from collections.abc import Mapping
from typing import Any

import jevlin.tools as tools
from jevlin import (
    AuthError,
    ConfigError,
    HttpResponse,
    RetryPolicy,
    SnapshotGuardError,
)
from jevlin.errors import CallCapReached, SpendCapReached
from jevlin.rl import RolloutTag, RunBudget
from jevlin.timeutil import parse_published
from jevlin.tools import DEFAULT_ANSWER_KEY_RULES, AnswerKeyGuard, AsyncToolSet, ToolSet, ToolStats
from jevlin.types import SearchResult
from tests.fakes import CUTOFF, SENTINEL, FakeTransport, RecorderGate, has_part, no_response, ok, search_body, status
from tests.tool_fixtures import (
    MIDNIGHT,
    NOON,
    async_client,
    entry,
    fetch_reply,
    page,
    search_reply,
    sync_client,
    url,
)

OTHER = "2026-03-05T00:00:00Z"
A = "https://example.com/a"
B = "https://example.org/b"


def dated(*responses: HttpResponse, cutoff: str = CUTOFF, **kwargs: Any) -> tuple[ToolSet, FakeTransport]:
    transport = FakeTransport(*responses)
    client_kwargs = {k: kwargs.pop(k) for k in ("gate", "retry") if k in kwargs}
    return ToolSet(sync_client(transport, **client_kwargs), as_of=cutoff, **kwargs), transport


def results_of(obs: Mapping[str, object]) -> list[dict[str, Any]]:
    value = obs["results"]
    assert isinstance(value, list)
    return value


def search_error(text: str, sid: str = "s1", query: str = "q") -> dict[str, object]:
    return {"search_id": sid, "status": "error", "query": query, "results": [], "error": text}


def read_error(text: str, pid: str = "p1", page_url: str = A) -> dict[str, object]:
    return {"read_id": pid, "ref": pid, "status": "error", "url": page_url, "title": None, "text": "", "error": text}


# ---------------------------------------------------------------------------------------------- modes


class ModeTests(unittest.TestCase):
    def test_a_pinned_client_is_dated_at_its_pin_and_sends_no_as_of(self) -> None:
        transport = FakeTransport(search_reply(CUTOFF, entry(A), entry(B, "2026-03-01T14:00:00Z"), source="key"))
        ts = ToolSet(sync_client(transport, pinned_as_of=CUTOFF))
        obs = ts.search("q")
        self.assertEqual(transport.calls[0].json(), {"query": "q", "max_results": 10, "view": "merged"})
        self.assertEqual([r["url"] for r in results_of(obs)], [A])
        self.assertEqual(ts.stats().dropped_after_cutoff_instant, 1)

    def test_as_of_is_dated_and_sent(self) -> None:
        ts, transport = dated(search_reply(CUTOFF, entry(A)))
        ts.search("q")
        self.assertEqual(transport.calls[0].json(), {"query": "q", "as_of": CUTOFF, "max_results": 10, "view": "merged"})

    def test_a_pinned_client_and_an_equal_as_of(self) -> None:
        transport = FakeTransport(search_reply(CUTOFF, entry(A)))
        ts = ToolSet(sync_client(transport, pinned_as_of=CUTOFF), as_of="2026-03-01T01:00:00+01:00")
        self.assertEqual(ts.search("q")["status"], "ok")
        self.assertEqual(transport.calls[0].json()["as_of"], CUTOFF)

    def test_a_pinned_client_and_another_as_of_is_refused_when_built(self) -> None:
        transport = FakeTransport()
        with self.assertRaises(ValueError) as cm:
            ToolSet(sync_client(transport, pinned_as_of=CUTOFF), as_of=OTHER)
        self.assertEqual(str(cm.exception), "as_of must be the client's pinned_as_of")
        self.assertEqual(transport.calls, [])

    def test_neither_dated_nor_live_is_refused(self) -> None:
        cases: list[dict[str, Any]] = [{}, {"live": False}]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError) as cm:
                    ToolSet(sync_client(FakeTransport()), **kwargs)
                self.assertEqual(
                    str(cm.exception), "a ToolSet is dated (a pinned client or as_of) or explicitly live=True"
                )

    def test_live_true_is_live_with_no_as_of_and_no_time_filter(self) -> None:
        transport = FakeTransport(search_reply(None, entry(A, "2026-03-01T14:00:00Z")))
        ts = ToolSet(sync_client(transport), live=True)
        obs = ts.search("q")
        self.assertEqual(transport.calls[0].json(), {"query": "q", "max_results": 10, "view": "merged"})
        self.assertEqual(len(results_of(obs)), 1)
        self.assertEqual(ts.stats().dropped_after_cutoff_instant, 0)

    def test_dated_and_live_together_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            ToolSet(sync_client(FakeTransport()), as_of=CUTOFF, live=True)
        with self.assertRaises(ValueError):
            ToolSet(sync_client(FakeTransport(), pinned_as_of=CUTOFF), live=True)

    def test_live_must_be_a_bool(self) -> None:
        for bad in (1, "yes", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ToolSet(sync_client(FakeTransport()), live=bad)  # type: ignore[arg-type]

    def test_as_of_is_checked_as_the_client_checks_it(self) -> None:
        for bad in ("2026-03-01", "2026-03-01T00:00:00", dt.datetime(2026, 3, 1), "2026-03-01T00:00:00.5Z"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ToolSet(sync_client(FakeTransport()), as_of=bad)

    def test_the_client_class_matches_the_tool_set(self) -> None:
        with self.assertRaises(ValueError):
            ToolSet(async_client(FakeTransport()), as_of=CUTOFF)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            AsyncToolSet(sync_client(FakeTransport()), as_of=CUTOFF)  # type: ignore[arg-type]

    def test_the_bounds(self) -> None:
        rows: list[tuple[str, tuple[object, ...], tuple[int, ...]]] = [
            ("max_searches", (-1, 101, True, 2.0, "5", None), (0, 100)),
            ("max_reads", (-1, 101, False, "3"), (0, 100)),
            ("max_results", (0, 11, True, "10"), (1, 10)),
            ("read_chars", (0, 50001, True, 6000.0), (1, 50000)),
        ]
        for name, bad, good in rows:
            for value in bad:
                with self.subTest(name=name, value=value):
                    kwargs: dict[str, Any] = {name: value}
                    with self.assertRaises(ValueError):
                        ToolSet(sync_client(FakeTransport()), as_of=CUTOFF, **kwargs)
            for value in good:
                with self.subTest(name=name, value=value):
                    ok_kwargs: dict[str, Any] = {name: value}
                    ToolSet(sync_client(FakeTransport()), as_of=CUTOFF, **ok_kwargs)

    def test_rollout_is_a_rollout_tag(self) -> None:
        class BadTag:
            def to_wire(self) -> dict[str, str]:
                return {"question_id": "a b", "rollout_id": "r"}

        for bad in ({"question_id": "q", "rollout_id": "r"}, "q", BadTag()):
            with self.subTest(bad=type(bad).__name__):
                with self.assertRaises(ValueError):
                    ToolSet(sync_client(FakeTransport()), as_of=CUTOFF, rollout=bad)  # type: ignore[arg-type]

    def test_guard_is_an_answer_key_guard(self) -> None:
        with self.assertRaises(ValueError):
            ToolSet(sync_client(FakeTransport()), as_of=CUTOFF, guard=DEFAULT_ANSWER_KEY_RULES)  # type: ignore[arg-type]

    def test_repr_names_the_mode_and_no_key(self) -> None:
        text = repr(ToolSet(sync_client(FakeTransport()), as_of=CUTOFF))
        self.assertIn("dated", text)
        self.assertFalse(has_part(text))
        self.assertIn("live", repr(ToolSet(sync_client(FakeTransport()), live=True)))


# ---------------------------------------------------------------------------------------------- definitions


def _schema(field: str) -> dict[str, object]:
    return {
        "type": "object",
        "properties": {field: {"type": "string", "minLength": 1}},
        "required": [field],
        "additionalProperties": False,
    }


SEARCH_TEXT = "Search the web. Returns up to 10 results with a title, URL, snippet and date."
READ_TEXT = "Read one web page by its URL, from a search result."


class DefinitionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ts = ToolSet(sync_client(FakeTransport()), as_of=CUTOFF)

    def test_openai(self) -> None:
        self.assertEqual(
            self.ts.definitions("openai"),
            [
                {"type": "function", "function": {"name": "search", "description": SEARCH_TEXT, "parameters": _schema("query")}},
                {"type": "function", "function": {"name": "read", "description": READ_TEXT, "parameters": _schema("url")}},
            ],
        )

    def test_anthropic(self) -> None:
        self.assertEqual(
            self.ts.definitions("anthropic"),
            [
                {"name": "search", "description": SEARCH_TEXT, "input_schema": _schema("query")},
                {"name": "read", "description": READ_TEXT, "input_schema": _schema("url")},
            ],
        )

    def test_mcp(self) -> None:
        self.assertEqual(
            self.ts.definitions("mcp"),
            [
                {"name": "search", "description": SEARCH_TEXT, "inputSchema": _schema("query")},
                {"name": "read", "description": READ_TEXT, "inputSchema": _schema("url")},
            ],
        )

    def test_each_schema_field_by_field(self) -> None:
        for style, key in (("openai", "parameters"), ("anthropic", "input_schema"), ("mcp", "inputSchema")):
            for tool, field in zip(self.ts.definitions(style), ("query", "url")):
                spec = tool["function"] if style == "openai" else tool
                assert isinstance(spec, dict)
                schema = spec[key]
                assert isinstance(schema, dict)
                with self.subTest(style=style, field=field):
                    self.assertEqual(set(schema), {"type", "properties", "required", "additionalProperties"})
                    self.assertEqual(schema["type"], "object")
                    self.assertEqual(schema["properties"], {field: {"type": "string", "minLength": 1}})
                    self.assertEqual(schema["required"], [field])
                    self.assertIs(schema["additionalProperties"], False)

    def test_no_definition_names_a_cutoff_a_date_or_a_provider(self) -> None:
        for style in ("openai", "anthropic", "mcp"):
            text = json.dumps(self.ts.definitions(style)).lower()
            for word in ("as_of", "cutoff", "2026", "perplexity", "jevlin", "provider", "before", "after", "pinned"):
                with self.subTest(style=style, word=word):
                    self.assertNotIn(word, text)

    def test_max_results_is_in_the_search_description(self) -> None:
        ts = ToolSet(sync_client(FakeTransport()), as_of=CUTOFF, max_results=3)
        self.assertEqual(
            ts.definitions("anthropic")[0]["description"],
            "Search the web. Returns up to 3 results with a title, URL, snippet and date.",
        )

    def test_another_style_is_refused(self) -> None:
        for bad in ("OpenAI", "", "gemini", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.ts.definitions(bad)  # type: ignore[arg-type]

    def test_each_call_returns_fresh_objects(self) -> None:
        first = self.ts.definitions("mcp")
        schema = first[0]["inputSchema"]
        assert isinstance(schema, dict)
        schema["properties"]["as_of"] = {"type": "string"}
        self.assertEqual(self.ts.definitions("mcp")[0]["inputSchema"], _schema("query"))


# ---------------------------------------------------------------------------------------------- search


class SearchObservationTests(unittest.TestCase):
    def test_an_ok_search(self) -> None:
        ts, transport = dated(
            search_reply(
                NOON,
                entry(A, "2026-02-27T10:00:00Z", title="Example title 1"),
                entry(B, None, title="Example title 2"),
            ),
            cutoff=NOON,
        )
        self.assertEqual(
            ts.search("q"),
            {
                "search_id": "s1",
                "status": "ok",
                "query": "q",
                "results": [
                    {"ref": "s1.r1", "title": "Example title 1", "url": A, "snippet": "Example snippet.", "date": "2026-02-27"},
                    {"ref": "s1.r2", "title": "Example title 2", "url": B, "snippet": "Example snippet.", "date": None},
                ],
            },
        )
        self.assertEqual(transport.calls[0].json(), {"query": "q", "as_of": NOON, "max_results": 10, "view": "merged"})

    def test_the_date_is_the_utc_day_of_published(self) -> None:
        # 22:00 at -05:00 is 03:00Z the next day: the model sees the UTC day, never a day after the cutoff's
        ts, _ = dated(search_reply(NOON, entry(A, "2026-02-28T22:00:00-05:00")), cutoff=NOON)
        self.assertEqual(results_of(ts.search("q"))[0]["date"], "2026-03-01")

    def test_no_results(self) -> None:
        ts, _ = dated(search_reply(CUTOFF))
        self.assertEqual(ts.search("q"), {"search_id": "s1", "status": "no_results", "query": "q", "results": []})

    def test_the_first_max_results_kept_pages_numbered_from_1(self) -> None:
        entries = [entry(f"https://example.com/{i}") for i in range(5)]
        entries.insert(0, entry("https://example.com/late", "2026-03-01T14:00:00Z"))
        ts, transport = dated(search_reply(NOON, *entries), cutoff=NOON, max_results=2)
        obs = ts.search("q")
        self.assertEqual(
            [(r["ref"], r["url"]) for r in results_of(obs)],
            [("s1.r1", "https://example.com/0"), ("s1.r2", "https://example.com/1")],
        )
        self.assertEqual(transport.calls[0].json()["max_results"], 2)

    def test_search_ids_count_up(self) -> None:
        ts, _ = dated(search_reply(CUTOFF), search_reply(CUTOFF))
        self.assertEqual(ts.search("q")["search_id"], "s1")
        self.assertEqual(ts.search("q")["search_id"], "s2")

    def test_call_returns_compact_json_with_non_ascii_kept(self) -> None:
        ts, _ = dated(search_reply(CUTOFF))
        text = ts.call("search", {"query": "café"})
        self.assertEqual(text, '{"search_id":"s1","status":"no_results","query":"café","results":[]}')

    def test_call_takes_a_json_text(self) -> None:
        ts, transport = dated(search_reply(CUTOFF))
        self.assertEqual(json.loads(ts.call("search", '{"query": "q"}'))["status"], "no_results")
        self.assertEqual(transport.calls[0].json()["query"], "q")

    def test_merged_and_raw_of_different_lengths_is_unreadable(self) -> None:
        # not reachable through the client (both come from one list); the shared function refuses it
        result = SearchResult.from_wire(search_body(merged=[entry(A)]))
        cut = SearchResult(
            request_id=None, as_of=None, candidates=(), merged=result.merged, filters_applied=None, usage=None, raw={}
        )
        cfg = tools._configure(None, CUTOFF, False, None, 5, 3, 10, 6000, None)
        obs, after, excluded = tools._search_observation(cfg, tools._Admitted("s1", "q"), cut)
        self.assertEqual(obs, search_error("unreadable response"))
        self.assertEqual((after, excluded), (0, 0))


# ---------------------------------------------------------------------------------------------- read


class LoneSurrogateTests(unittest.TestCase):
    """A server string with a lone surrogate (valid JSON, not valid UTF-8) is repaired, so the observation encodes."""

    def test_a_search_result_with_a_lone_surrogate(self) -> None:
        torn = entry("https://example.com/\ud83d", title="Example title \ud83d")
        torn["excerpts"] = ["Example snippet \udc00."]
        ts, _ = dated(search_reply(CUTOFF, torn))
        out = ts.call("search", {"query": "q"})
        out.encode("utf-8")
        result = results_of(json.loads(out))[0]
        self.assertEqual(
            (result["title"], result["url"], result["snippet"]),
            ("Example title ?", "https://example.com/?", "Example snippet ?."),
        )

    def test_a_read_with_a_lone_surrogate(self) -> None:
        ts, _ = dated(fetch_reply(CUTOFF, page(content="Example text \ud83d", title="Example title \ud83d")))
        obs = ts.read(A)
        json.dumps(obs, ensure_ascii=False).encode("utf-8")
        self.assertEqual((obs["title"], obs["text"]), ("Example title ?", "Example text ?"))

    def test_a_cut_inside_a_pair_by_read_chars(self) -> None:
        ts, _ = dated(fetch_reply(CUTOFF, page(content="Example \U0001f600 text")), read_chars=9)
        out = ts.call("read", {"url": A})
        out.encode("utf-8")  # read_chars counts code points, so no pair is ever cut here
        self.assertEqual(json.loads(out)["text"], "Example \U0001f600")


class ReadCutoffTests(unittest.TestCase):
    """A dated read withholds a page published after the cutoff instant, as the search drops it."""

    def read(self, cutoff: str, published: str | None, **page_kwargs: Any) -> tuple[dict[str, object], ToolStats]:
        fetched = page(**page_kwargs)
        if published is not None:
            fetched["published"] = published
        ts, _ = dated(fetch_reply(cutoff, fetched), cutoff=cutoff)
        return ts.read(A), ts.stats()

    def test_a_page_the_search_drops_is_withheld_from_a_read(self) -> None:
        late = "https://example.com/late"
        fetched = {**page(content="Example text written late.", page_url=late), "published": "2026-03-01T23:00:00Z"}
        ts, transport = dated(
            search_reply(NOON, entry(late, "2026-03-01T23:00:00Z")), fetch_reply(NOON, fetched), cutoff=NOON
        )
        self.assertEqual(ts.search("q")["status"], "no_results")
        self.assertEqual(
            ts.read(late),
            {"read_id": "p1", "ref": "p1", "status": "no_content", "url": late, "title": None, "text": ""},
        )
        self.assertEqual(len(transport.calls), 2)  # the read was sent, and it counts
        stats = ts.stats()
        self.assertEqual((stats.reads, stats.dropped_after_cutoff_instant), (1, 2))

    def test_the_read_filter_uses_the_search_rules(self) -> None:
        rows: list[tuple[str, str | None, bool]] = [
            (NOON, "2026-03-01T12:00:01Z", True),
            (NOON, "2026-03-01T12:00:00.0000001Z", True),
            (NOON, "2026-03-01T12:00:00Z", False),
            (NOON, "2026-03-01t13:00:00Z", True),
            (NOON, "2026-03-01t12:00:00z", False),
            (NOON, "2026-03-01T11:00:00Z", False),
            (NOON, "2026-03-01", False),
            (NOON, None, False),
            (NOON, "not a date", False),
            (MIDNIGHT, "2026-03-01", True),
            (MIDNIGHT, "2026/03/01", True),
            (MIDNIGHT, "2026-02-28", False),
        ]
        for cutoff, published, withheld in rows:
            with self.subTest(cutoff=cutoff, published=published):
                obs, stats = self.read(cutoff, published)
                self.assertEqual(obs["status"], "no_content" if withheld else "ok")
                self.assertEqual(obs["text"], "" if withheld else "Example text.")
                self.assertEqual(stats.dropped_after_cutoff_instant, 1 if withheld else 0)
                self.assertEqual(stats.reads, 1)

    def test_a_late_page_is_withheld_whatever_its_status(self) -> None:
        obs, stats = self.read(NOON, "2026-03-01T13:00:00Z", status="failed", content=None, reason="blocked")
        self.assertEqual((obs["status"], stats.dropped_after_cutoff_instant), ("no_content", 1))

    def test_a_live_read_is_not_filtered(self) -> None:
        fetched = {**page(), "published": "2026-03-01T23:00:00Z"}
        transport = FakeTransport(fetch_reply(None, fetched))
        ts = ToolSet(sync_client(transport), live=True)
        self.assertEqual(ts.read(A)["status"], "ok")
        self.assertEqual(ts.stats().dropped_after_cutoff_instant, 0)


class ReadObservationTests(unittest.TestCase):
    def read(self, *pages: dict[str, object], **kwargs: Any) -> tuple[dict[str, object], FakeTransport]:
        ts, transport = dated(fetch_reply(CUTOFF, *pages), **kwargs)
        return ts.read(A), transport

    def test_an_ok_read(self) -> None:
        obs, transport = self.read(page())
        self.assertEqual(
            obs,
            {"read_id": "p1", "ref": "p1", "status": "ok", "url": A, "title": "Example title 1", "text": "Example text."},
        )
        self.assertEqual(transport.calls[0].json(), {"pages": [{"url": A}], "as_of": CUTOFF, "max_chars": 6000})

    def test_the_text_is_cut_to_read_chars(self) -> None:
        obs, _ = self.read(page(content="x" * 7000))
        self.assertEqual(obs["text"], "x" * 6000)
        obs, transport = self.read(page(content="y" * 2000), read_chars=10)
        self.assertEqual(obs["text"], "y" * 10)
        # the client asks for at least 1000 characters: a smaller read_chars is cut here
        self.assertEqual(transport.calls[0].json()["max_chars"], 1000)
        _, transport = self.read(page(), read_chars=1500)
        self.assertEqual(transport.calls[0].json()["max_chars"], 1500)

    def test_an_ok_page_without_text_is_no_content(self) -> None:
        for content in ("", "   \n", None):
            with self.subTest(content=content):
                obs, _ = self.read(page(content=content))
                self.assertEqual(
                    obs,
                    {"read_id": "p1", "ref": "p1", "status": "no_content", "url": A, "title": "Example title 1", "text": ""},
                )

    def test_the_failed_reasons_that_are_statuses(self) -> None:
        for reason, want in (("blocked", "blocked"), ("not_saved_at_as_of", "no_content"), ("unrendered", "no_content")):
            with self.subTest(reason=reason):
                obs, _ = self.read(page(status="failed", content=None, title=None, reason=reason))
                self.assertEqual(
                    obs, {"read_id": "p1", "ref": "p1", "status": want, "url": A, "title": None, "text": ""}
                )

    def test_the_error_messages(self) -> None:
        rows: list[tuple[dict[str, object], str]] = [
            (page(status="failed", content=None, reason="Fetch-Timeout!"), "read failed: fetchtimeout"),
            (page(status="failed", content=None), "read failed: missing"),
            (page(status="failed", content=None, reason="---"), "read failed: unknown"),
            (page(status="failed", content=None, reason="x" * 80), "read failed: " + "x" * 40),
            (page(status="not_recent", content=None), "not a page that a search returned"),
            # a reason that names a read status counts only on a failed page
            (page(status="not_recent", content=None, reason="blocked"), "not a page that a search returned"),
            (page(status="Pending", content=None), "page status pending"),
            (page(status="?!", content=None), "page status unknown"),
        ]
        for p, text in rows:
            with self.subTest(text=text):
                obs, _ = self.read(p)
                self.assertEqual(obs, read_error(text))

    def test_two_pages_is_unreadable(self) -> None:
        obs, _ = self.read(page(), page())
        self.assertEqual(obs, read_error("unreadable response"))

    def test_read_ids_count_up(self) -> None:
        ts, _ = dated(fetch_reply(CUTOFF, page()), fetch_reply(CUTOFF, page()))
        self.assertEqual(ts.read(A)["read_id"], "p1")
        self.assertEqual(ts.call("read", {"url": A}), json.dumps(
            {"read_id": "p2", "ref": "p2", "status": "ok", "url": A, "title": "Example title 1", "text": "Example text."},
            separators=(",", ":"),
        ))


# ---------------------------------------------------------------------------------------------- arguments


BAD_SEARCH_ARGUMENTS: list[object] = [
    {},
    {"query": ""},
    {"query": "  \t"},
    {"query": 5},
    {"query": None},
    {"query": ["q"]},
    {"query": "q", "as_of": CUTOFF},
    {"query": "q", "providers": ["x"]},
    {"q": "x"},
    "not json",
    '{"query": "a", "query": "b"}',
    '["q"]',
    "null",
    '{"query": "\\ud800"}',
    "[" * 100000,
    '{"query": ' + "9" * 5000 + "}",  # an integer past the JSON decoder's digit limit
    '{"query": {"a": ' * 2000 + '"q"' + "}" * 2000 + "}",
    None,
    5,
    ["q"],
    {"query": "x" * 4097},
    {"query": "é" * 2049},
]
BAD_READ_ARGUMENTS: list[object] = [
    {},
    {"url": "s_" + "0" * 32},  # a source id: the client would read it, but it is not a URL
    {"url": ""},
    {"url": "ftp://example.com/a"},
    {"url": "https://"},
    {"url": "example.com/a"},
    {"url": "https://example.com/a b"},
    {"url": "https://example.com/a\n"},
    {"url": "HTTPS://example.com/a"},
    {"url": "https://example.com/" + "a" * 2048},
    {"url": "https://" + "ex\u00e4mple.com/a"},  # the client refuses a non-ASCII URL
    {"url": "https://" + "user" + "@" + "example.com/a"},
    {"url": "https://" + ":443/a"},  # no host
    {"url": A, "as_of": CUTOFF},
    {"url": [A]},
    {"page": A},
    '{"url": "https://example.com/a", "url": "https://example.com/a"}',
    "not json",
    None,
]


class ArgumentTests(unittest.TestCase):
    def test_bad_search_arguments_are_refused_unsent_and_uncounted(self) -> None:
        ts, transport = dated(search_reply(CUTOFF))
        for args in BAD_SEARCH_ARGUMENTS:
            with self.subTest(args=repr(args)[:60]):
                self.assertEqual(
                    json.loads(ts.call("search", args)),
                    {"status": "error", "error": "invalid arguments: give query as a non-empty string"},
                )
        self.assertEqual(transport.calls, [])
        self.assertEqual(ts.stats().searches, 0)
        self.assertEqual(ts.search("q")["search_id"], "s1")

    def test_bad_read_arguments_are_refused_unsent_and_uncounted(self) -> None:
        ts, transport = dated(fetch_reply(CUTOFF, page()))
        for args in BAD_READ_ARGUMENTS:
            with self.subTest(args=repr(args)[:60]):
                self.assertEqual(
                    json.loads(ts.call("read", args)),
                    {"status": "error", "error": "invalid arguments: give url as one http(s) URL"},
                )
        self.assertEqual(transport.calls, [])
        self.assertEqual(ts.stats().reads, 0)
        self.assertEqual(ts.read(A)["read_id"], "p1")

    def test_the_longest_query_and_url_are_sent(self) -> None:
        ts, transport = dated(search_reply(CUTOFF), fetch_reply(CUTOFF, page(page_url="x")))
        ts.search("é" * 2048)  # 4096 bytes
        long_url = "https://example.com/" + "a" * (2048 - len("https://example.com/"))
        ts.read(long_url)
        self.assertEqual(len(transport.calls), 2)

    def test_an_unknown_tool(self) -> None:
        ts, transport = dated()
        for name in ("browse", "Search", "", None, "submit_answer"):
            with self.subTest(name=name):
                self.assertEqual(
                    ts.call(name, {"query": "q"}),  # type: ignore[arg-type]
                    '{"status":"error","error":"tool not available"}',
                )
        self.assertEqual(transport.calls, [])


# ---------------------------------------------------------------------------------------------- budget


class _GapCounters:
    """Counters whose first read of `searches` returns the count it read only once a second caller has reached the
    tool set (reading the count too, or finding its lock held): the gap between the budget check and the increment,
    held open. A stand-in for the tool set's counters."""

    def __init__(self, inside: threading.Event, second: threading.Event) -> None:
        self._count = 0
        self._inside = inside
        self._second = second
        self._held = False
        self.reads = 0
        self.dropped_after_cutoff_instant = 0
        self.dropped_answer_key = 0
        self.refused_answer_key = 0

    @property
    def searches(self) -> int:
        seen = self._count
        if self._held:
            self._second.set()
        else:
            self._held = True
            self._inside.set()
            if not self._second.wait(10):  # a bound on a hang only: a second caller always arrives
                raise AssertionError("no second caller reached the tool set")
        return seen

    @searches.setter
    def searches(self, value: int) -> None:
        self._count = value


class _SignallingLock:
    """A lock that, when a caller finds it held, says so before waiting for it."""

    def __init__(self, waiting: threading.Event) -> None:
        self._lock = threading.Lock()
        self._waiting = waiting

    def __enter__(self) -> bool:
        if not self._lock.acquire(blocking=False):
            self._waiting.set()
            self._lock.acquire()
        return True

    def __exit__(self, *exc: object) -> None:
        self._lock.release()


class SharedToolSetTests(unittest.TestCase):
    def test_two_threads_with_one_search_left_send_exactly_one(self) -> None:
        # the first search stops between the budget check and the increment until the second arrives; under the
        # tool set's lock the second waits for the first to count, so it finds the budget spent
        inside, second = threading.Event(), threading.Event()
        ts, transport = dated(search_reply(CUTOFF, entry(A)), search_reply(CUTOFF, entry(A)), max_searches=1)
        setattr(ts, "_counters", _GapCounters(inside, second))
        setattr(ts, "_lock", _SignallingLock(second))
        outs: list[str] = []
        first = threading.Thread(target=lambda: outs.append(ts.call("search", {"query": "a"})))
        first.start()
        self.assertTrue(inside.wait(10))
        other = threading.Thread(target=lambda: outs.append(ts.call("search", {"query": "b"})))
        other.start()
        first.join(10)
        other.join(10)
        self.assertFalse(first.is_alive() or other.is_alive())
        self.assertEqual(len(transport.calls), 1)
        self.assertCountEqual([json.loads(out).get("error") for out in outs], ["budget exhausted", None])


class BudgetTests(unittest.TestCase):
    def test_max_searches_1(self) -> None:
        ts, transport = dated(search_reply(CUTOFF), max_searches=1)
        self.assertEqual(ts.search("q")["status"], "no_results")
        self.assertEqual(ts.search("q"), {"status": "error", "error": "budget exhausted"})
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(ts.stats().searches, 1)

    def test_max_reads_1(self) -> None:
        ts, transport = dated(fetch_reply(CUTOFF, page()), max_reads=1)
        self.assertEqual(ts.read(A)["status"], "ok")
        self.assertEqual(ts.call("read", {"url": A}), '{"status":"error","error":"budget exhausted"}')
        self.assertEqual(len(transport.calls), 1)

    def test_zero_allows_none_and_the_budget_comes_before_the_arguments(self) -> None:
        ts, transport = dated(max_searches=0, max_reads=0)
        self.assertEqual(ts.search("q"), {"status": "error", "error": "budget exhausted"})
        self.assertEqual(ts.call("search", {"bad": 1}), '{"status":"error","error":"budget exhausted"}')
        self.assertEqual(ts.read(A), {"status": "error", "error": "budget exhausted"})
        self.assertEqual(transport.calls, [])

    def test_a_failed_call_still_counts(self) -> None:
        ts, transport = dated(no_response(), search_reply(CUTOFF), max_searches=2)
        self.assertEqual(ts.search("q"), search_error("transport error"))
        self.assertEqual(ts.search("q")["search_id"], "s2")
        self.assertEqual(ts.search("q"), {"status": "error", "error": "budget exhausted"})
        self.assertEqual(len(transport.calls), 2)


# ---------------------------------------------------------------------------------------------- errors


def _fast_retry() -> RetryPolicy:
    return RetryPolicy(base_wait_s=1.0, max_backoff_s=1.0, max_retry_after_s=1.0, max_total_wait_s=0.0)


OBSERVED_ROWS: list[tuple[str, list[HttpResponse], dict[str, Any], str]] = [
    ("no response", [no_response()], {}, "transport error"),
    ("429 past the Retry-After ceiling", [status(429, {"retry-after": "100000"})], {}, "rate limited"),
    ("429 past the total wait", [status(429)], {"retry": _fast_retry()}, "rate limited"),
    ("503 twice", [status(503), status(503)], {}, "http 503"),
    ("400", [status(400)], {}, "http 400"),
    ("404", [status(404)], {}, "http 404"),
    ("409", [status(409)], {}, "http 409"),
    ("200 not JSON", [HttpResponse(status=200, body=b"<html>")], {}, "unreadable response"),
    ("302", [HttpResponse(status=302, body=b"")], {}, "unreadable response"),
    ("a body over the cap", [HttpResponse(status=200, error="body too large")], {}, "unreadable response"),
]


def _raise_rows() -> list[tuple[str, list[HttpResponse], dict[str, Any], type[BaseException], tuple[str, ...]]]:
    both = ("search", "read")
    return [
        ("401", [status(401)], {}, AuthError, both),
        ("402", [status(402)], {}, AuthError, both),
        ("403", [status(403)], {}, AuthError, both),
        ("another cutoff", [search_reply(OTHER)], {}, SnapshotGuardError, ("search",)),
        ("another cutoff", [fetch_reply(OTHER, page())], {}, SnapshotGuardError, ("read",)),
        ("a call cap", [], {"gate": RunBudget(max_searches=0, max_reads=0)}, CallCapReached, both),
        (
            "a spend cap",
            [],
            {"gate": RunBudget(max_spend_micros=0, worst_case_micros={"search": 1, "read": 1})},
            SpendCapReached,
            both,
        ),
        ("a ConfigError", [], {"gate": RecorderGate(fail_before=ConfigError("bad"))}, ConfigError, both),
        ("anything else", [], {"gate": RecorderGate(fail_before=RuntimeError("bad"))}, RuntimeError, both),
    ]


class ErrorTableTests(unittest.TestCase):
    def test_what_the_service_did_is_an_observation_with_no_exception_text(self) -> None:
        for name, responses, kwargs, text in OBSERVED_ROWS:
            for tool in ("search", "read"):
                with self.subTest(name=name, tool=tool):
                    ts, _ = dated(*responses, **kwargs)
                    out = ts.call(tool, {"query": "q"} if tool == "search" else {"url": A})
                    want = search_error(text) if tool == "search" else read_error(text)
                    self.assertEqual(json.loads(out), want)
                    for leak in ("status=", "code=", "request_id", "synthetic", "Error"):
                        self.assertNotIn(leak, out)
                    self.assertFalse(has_part(out))

    def test_what_stops_the_run_raises_unchanged(self) -> None:
        for name, responses, kwargs, exc, which in _raise_rows():
            for tool in which:
                with self.subTest(name=name, tool=tool):
                    ts, _ = dated(*responses, **kwargs)
                    with self.assertRaises(exc):
                        if tool == "search":
                            ts.search("q")
                        else:
                            ts.read(A)

    def test_a_snapshot_guard_error_is_never_an_observation(self) -> None:
        # a result dated after the cutoff's day: the client's guard stops the run, and nothing reaches the model
        ts, _ = dated(search_reply(CUTOFF, entry(A, "2026-03-02")))
        with self.assertRaises(SnapshotGuardError):
            ts.call("search", {"query": "q"})
        self.assertEqual(ts.stats().searches, 1)


# ---------------------------------------------------------------------------------------------- the same-day filter

# (published, kept): the same-day filter rows
NOON_ROWS: list[tuple[str | None, bool]] = [
    ("2026-03-01T23:00:00Z", False),  # 23:00Z that day: dropped
    ("2026-03-01", True),  # date-only that day: kept (it may come from that morning)
    ("2026-03-01T14:00", False),  # naive T14:00 that day: read as UTC, dropped
    ("2026-03-01T12:00:00Z", True),  # exactly the cutoff: kept
    ("2026-03-01T12:00:01Z", False),
    ("2026-03-01T11:59:59Z", True),
    ("2026-03-01T23:00:00z", False),  # a lowercase z reads as UTC
    ("2026-03-01t13:00:00Z", False),  # a lowercase t separates the date and the time
    ("2026-03-01t12:00:00z", True),  # exactly the cutoff, lowercase t and z: kept
    ("2026-03-01 13:00:00+00:00", False),  # a space for the T
    ("2026-03-01T13:00:00+02:00", True),  # 11:00Z
    ("2026-03-01T25:00:00Z", True),  # unparseable: kept, left to the day guard
    ("2026-02-28", True),
    (None, True),  # missing
    # the other date-only forms of the cutoff's day: kept, as the plain form is
    ("2026/03/01", True),
    ("20260301", True),
    ("2026-W09-7", True),
    ("2026-060", True),
    ("2026-03-01Z", True),
    (" 2026-03-01T23:00:00Z ", False),  # white space around a timed value
    # more than 6 fraction digits: cut to 6; with a digit that is not zero cut off, left out from 2 us before T
    ("2026-03-01T12:00:00.0000001Z", False),
    ("2026-03-01T12:00:00,0000001Z", False),
    ("2026-03-01T11:59:59.9999985Z", False),  # 11:59:59.999998 once cut: 2 us before T
    ("2026-03-01T11:59:59.9999975Z", True),  # 11:59:59.999997 once cut: 3 us before T
    ("2026-03-01T17:30:00+05:30:00.0000001", False),  # a fraction in the offset
    ("2026-03-01T12:00:00.0000000Z", True),  # only zeros cut off: exactly T, kept
    ("2026-03-01T12:00:00.000000000+00:00", True),
    ("2026-03-01T11:59:59.999999Z", True),
    ("2026-03-01T12:00:00.000001Z", False),
]
MIDNIGHT_ROWS: list[tuple[str | None, bool]] = [
    ("2026-03-01T14:00:00Z", False),  # 14:00Z on the cutoff's day: dropped
    ("2026-03-01T00:00:00Z", True),  # timed exactly 00:00:00Z: not after the cutoff, kept
    # a date-only page dated the midnight cutoff's own day starts at the cutoff, so it can only come from the
    # cutoff or later: dropped
    ("2026-03-01", False),
    ("2026-02-28", True),  # the previous day's date-only page: kept
    ("2026-02-28T23:59:59Z", True),
    ("2026-03-01T05:00:00+06:00", True),  # 23:00Z the day before
    ("2026-03-01T00:00:01Z", False),
    # the other date-only forms: the cutoff's day is dropped, the day before is kept
    ("2026/03/01", False),
    ("2026/02/28", True),
    ("20260301", False),
    ("20260228", True),
    ("2026-W09-7", False),  # the Sunday of ISO week 9: 1 March 2026
    ("2026-W09-6", True),
    ("2026-060", False),  # ordinal day 60: 1 March 2026
    ("2026-059", True),
    (" 2026-03-01\n", False),  # white space around it
    ("2026-03-01Z", False),  # one trailing Z or z
    ("2026-03-01z", False),
    ("2026-02-28Z", True),
    ("2026-366", True),  # 2026 has 365 days: not a day, kept and left to the day guard
    ("2026-000", True),
    ("2026-0601", True),  # not one of the forms as a whole
]


class SameDayFilterTests(unittest.TestCase):
    def check(self, cutoff: str, published: str | None, kept: bool) -> None:
        ts, _ = dated(search_reply(cutoff, entry(A, published)), cutoff=cutoff)
        obs = ts.search("q")
        self.assertEqual(obs["status"], "ok" if kept else "no_results")
        self.assertEqual(ts.stats().dropped_after_cutoff_instant, 0 if kept else 1)

    def test_at_a_noon_cutoff(self) -> None:
        for published, kept in NOON_ROWS:
            with self.subTest(published=published):
                self.check(NOON, published, kept)

    def test_at_a_midnight_cutoff(self) -> None:
        for published, kept in MIDNIGHT_ROWS:
            with self.subTest(published=published):
                self.check(MIDNIGHT, published, kept)

    def test_a_date_only_page_on_a_midnight_cutoffs_day_is_dropped(self) -> None:
        # the midnight rule, on its own
        self.check(MIDNIGHT, "2026-03-01", False)
        self.check(NOON, "2026-03-01", True)

    def test_the_filter_reads_the_raw_text_and_counts_every_drop(self) -> None:
        ts, _ = dated(
            search_reply(
                NOON,
                entry("https://example.com/1", "2026-03-01T13:00:00Z"),
                entry("https://example.com/2", "2026-03-01"),
                entry("https://example.com/3", "2026-03-01T12:30"),
                entry("https://example.com/4", "2026-02-01T00:00:00Z"),
            ),
            cutoff=NOON,
        )
        obs = ts.search("q")
        self.assertEqual(
            [(r["ref"], r["url"]) for r in results_of(obs)],
            [("s1.r1", "https://example.com/2"), ("s1.r2", "https://example.com/4")],
        )
        self.assertEqual(ts.stats().dropped_after_cutoff_instant, 2)

    def test_after_cutoff_directly(self) -> None:
        noon = dt.datetime(2026, 3, 1, 12, tzinfo=dt.timezone.utc)
        midnight = dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)
        for published, kept in NOON_ROWS:
            with self.subTest(cutoff="noon", published=published):
                self.assertEqual(tools.after_cutoff(published, noon), not kept)
        for published, kept in MIDNIGHT_ROWS:
            with self.subTest(cutoff="midnight", published=published):
                self.assertEqual(tools.after_cutoff(published, midnight), not kept)
        for odd in ("", "Z", 5, b"2026-03-02", "2026-13-01", "2026-03-0", "٢٠٢٦-03-02", "2026-03-02junk"):
            with self.subTest(odd=repr(odd)):
                self.assertFalse(tools.after_cutoff(odd, noon))

    def test_an_ordinal_day_counts_leap_years(self) -> None:
        last_of_2024 = dt.datetime(2024, 12, 31, tzinfo=dt.timezone.utc)
        self.assertTrue(tools.after_cutoff("2024-366", last_of_2024))  # 31 December 2024
        self.assertFalse(tools.after_cutoff("2024-365", last_of_2024))
        self.assertFalse(tools.after_cutoff("2025-366", dt.datetime(2025, 12, 31, tzinfo=dt.timezone.utc)))
        self.assertFalse(tools.after_cutoff("0000-001", last_of_2024))

    def test_a_cutoff_with_no_utc_offset_reads_as_utc(self) -> None:
        class NoOffset(dt.tzinfo):
            def utcoffset(self, d: dt.datetime | None, /) -> dt.timedelta | None:
                return None

            def dst(self, d: dt.datetime | None, /) -> dt.timedelta | None:
                return None

            def tzname(self, d: dt.datetime | None, /) -> str | None:
                return None

        for cutoff in (dt.datetime(2026, 3, 1, 12), dt.datetime(2026, 3, 1, 12, tzinfo=NoOffset())):
            for published, kept in NOON_ROWS:
                with self.subTest(cutoff=repr(cutoff), published=published):
                    self.assertEqual(tools.after_cutoff(published, cutoff), not kept)
        for cutoff in (dt.datetime(2026, 3, 1), dt.datetime(2026, 3, 1, tzinfo=NoOffset())):
            for published, kept in MIDNIGHT_ROWS:
                with self.subTest(cutoff=repr(cutoff), published=published):
                    self.assertEqual(tools.after_cutoff(published, cutoff), not kept)

    def test_the_filter_never_raises(self) -> None:
        earliest = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
        latest = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
        for published, cutoff in (
            ("0001-01-01T00:00:00.0000001Z", earliest),
            ("9999-12-31T23:59:59.9999999Z", latest),
            ("0001-01-01T00:00:00+23:59", earliest),
            ("9999-12-31T23:59:59-23:59", latest),
            ("9999-365", latest),
            ("2026-03-01T12:00:00.0000001Z", dt.datetime(2026, 3, 1, 12)),
        ):
            with self.subTest(published=published):
                self.assertIsInstance(tools.after_cutoff(published, cutoff), bool)

    def test_a_bare_date_is_midnight_utc(self) -> None:
        # parse_published reads a bare date as that UTC day, which starts at midnight UTC
        self.assertEqual(parse_published("2026-03-01"), dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc))


# ---------------------------------------------------------------------------------------------- rollout, stats, keys


class RolloutAndStatsTests(unittest.TestCase):
    def test_rollout_reaches_both_bodies(self) -> None:
        tag = RolloutTag("q-1", "r-1", "g-1")
        ts, transport = dated(search_reply(CUTOFF), fetch_reply(CUTOFF, page()), rollout=tag)
        ts.search("q")
        ts.read(A)
        want = {"question_id": "q-1", "rollout_id": "r-1", "group_id": "g-1"}
        self.assertEqual(transport.calls[0].json()["rollout"], want)
        self.assertEqual(transport.calls[1].json()["rollout"], want)

    def test_no_rollout_sends_none(self) -> None:
        ts, transport = dated(search_reply(CUTOFF), fetch_reply(CUTOFF, page()))
        ts.search("q")
        ts.read(A)
        self.assertNotIn("rollout", transport.calls[0].json())
        self.assertNotIn("rollout", transport.calls[1].json())

    def test_stats(self) -> None:
        guard = AnswerKeyGuard()
        ts, _ = dated(
            search_reply(NOON, entry(A), entry(B, "2026-03-01T13:00:00Z"), entry(url("github.com", "/x"))),
            fetch_reply(NOON, page()),
            cutoff=NOON,
            guard=guard,
        )
        ts.search("q")
        ts.read(url("kaggle.com", "/x"))
        ts.read(A)
        ts.search("")
        self.assertEqual(ts.stats(), ToolStats(searches=1, reads=1, dropped_after_cutoff_instant=1, dropped_answer_key=1, refused_answer_key=1))

    def test_no_observation_holds_the_key(self) -> None:
        ts, _ = dated(
            search_reply(CUTOFF, entry(A)),
            fetch_reply(CUTOFF, page()),
            status(400),
            no_response(),
            fetch_reply(CUTOFF, page(status="failed", content=None, reason=SENTINEL)),
            fetch_reply(CUTOFF, page(status=SENTINEL.upper(), content=None)),
            max_searches=3,
            max_reads=4,
        )
        outs = [
            ts.call("search", {"query": "q"}),
            ts.call("read", {"url": A}),
            ts.call("search", {"query": "q"}),
            ts.call("read", {"url": A}),
            ts.call("search", {"bad": 1}),
            ts.call("other", {}),
            ts.call("read", {"url": A}),
            ts.call("read", {"url": A}),
        ]
        self.assertEqual(json.loads(outs[-2])["error"], "read failed: unknown")
        self.assertEqual(json.loads(outs[-1])["error"], "page status unknown")
        for out in outs:
            self.assertFalse(has_part(out), out)

    def test_a_page_reason_or_status_holding_the_key_is_unknown(self) -> None:
        key_word = tools._safe(SENTINEL)  # the key as _safe would show it: lowercased, dashes dropped
        rows: list[tuple[dict[str, object], str]] = [
            (page(status="failed", content=None, reason=SENTINEL), "read failed: unknown"),
            (page(status=SENTINEL, content=None), "page status unknown"),
            (page(status="failed", content=None, reason=SENTINEL.upper()), "read failed: unknown"),
            (page(status="failed", content=None, reason="x" * 30 + SENTINEL), "read failed: unknown"),
            # past the 40 characters _safe keeps, in a spelling the whole-key check misses
            (page(status="failed", content=None, reason="x" * 30 + SENTINEL.upper()), "read failed: unknown"),
            (page(status="pre-" + SENTINEL.replace("-", "") + "-post", content=None), "page status unknown"),
            # the key with its dashes turned into underscores, which _safe keeps
            (page(status="failed", content=None, reason=SENTINEL.replace("-", "_")), "read failed: unknown"),
            (page(status="failed", content=None, reason="a <redacted> b"), "read failed: unknown"),
            (page(status="failed", content=None, reason="Some-Reason"), "read failed: somereason"),
        ]
        for fetched, error in rows:
            with self.subTest(error=error, page=fetched):
                ts, _ = dated(fetch_reply(CUTOFF, fetched))
                out = ts.call("read", {"url": A})
                self.assertEqual(json.loads(out)["error"], error)
                self.assertFalse(has_part(out), out)
                self.assertNotIn(key_word[:8], out)


# ---------------------------------------------------------------------------------------------- the module


ROOT = pathlib.Path(__file__).resolve().parent.parent


class ModuleTests(unittest.TestCase):
    def test_the_exports(self) -> None:
        self.assertEqual(
            sorted(tools.__all__),
            sorted(["ToolSet", "AsyncToolSet", "ToolStats", "AnswerKeyGuard", "DEFAULT_ANSWER_KEY_RULES"]),
        )

    def test_the_core_imports_neither_tools_nor_rl(self) -> None:
        for path in sorted((ROOT / "src" / "jevlin").glob("*.py")):
            if path.name == "tools.py":
                continue
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotRegex(text, r"jevlin\.tools|from \.tools|import tools\b")
                self.assertNotRegex(text, r"jevlin\.rl|from \.rl|import rl\b")

    def test_no_module_level_mutable_state(self) -> None:
        self.assertIsInstance(DEFAULT_ANSWER_KEY_RULES, tuple)
        self.assertTrue(all(isinstance(r, tuple) for r in DEFAULT_ANSWER_KEY_RULES))
        with self.assertRaises(TypeError):
            tools.READ_FAILED["blocked"] = "ok"  # type: ignore[index]
        for name, value in vars(tools).items():
            if name.startswith("__"):
                continue
            with self.subTest(name=name):
                self.assertNotIsInstance(value, (list, dict, set, bytearray))

    def test_the_descriptions_are_fixed_texts(self) -> None:
        self.assertEqual(tools.SEARCH_DESCRIPTION.format(n=10), SEARCH_TEXT)
        self.assertEqual(tools.READ_DESCRIPTION, READ_TEXT)
        self.assertIsNone(re.search(r"\{(?!n\})", tools.SEARCH_DESCRIPTION))


if __name__ == "__main__":
    unittest.main()
