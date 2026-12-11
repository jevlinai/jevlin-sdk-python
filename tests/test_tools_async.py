"""AsyncToolSet: the same fake answers through ToolSet and AsyncToolSet give byte-identical observations,
and the async counters are checked and incremented under a lock that is never held across the client call."""
import asyncio
import inspect
import json
import unittest
from typing import Any

from jevlin import AuthError, CallRecord, HttpResponse, JevlinError, SnapshotGuardError
from jevlin.rl import RolloutTag
from jevlin.tools import AnswerKeyGuard, AsyncToolSet, ToolSet
from tests.fakes import CUTOFF, Call, FakeTransport, no_response, ok, search_body, status
from tests.tool_fixtures import (
    NOON,
    BlockingTransport,
    async_client,
    entry,
    fetch_reply,
    page,
    search_reply,
    sync_client,
    url,
)

A = "https://example.com/a"


class _StopRun(JevlinError):
    """An operator's own reason to stop a run."""


class _StoppingGate:
    """A gate that stops every call before it is sent."""

    def before(self, kind: str) -> None:
        raise _StopRun("the operator stopped the run")

    def after(self, record: CallRecord) -> None:
        pass
B = "https://example.org/b"
GH = url("github.com", "/example/bench")

Step = tuple[str, object]
# (name, tool set kwargs, client kwargs, answers, calls)
SCENARIOS: list[tuple[str, dict[str, Any], dict[str, Any], list[HttpResponse], list[Step]]] = [
    (
        "searches: filter, guard, numbering, budget",
        {"as_of": NOON, "guard": AnswerKeyGuard(), "max_searches": 2, "rollout": RolloutTag("q-1", "r-1", "g-1")},
        {},
        [
            search_reply(
                NOON,
                entry(A, "2026-02-27T10:00:00Z"),
                entry(GH),
                entry(B, "2026-03-01T12:30:00Z"),
                entry("https://example.com/c", "2026-03-01"),
                entry("https://example.com/d", canonical=url("hf.co", "/datasets/x")),
            ),
            search_reply(NOON),
        ],
        [
            ("search", {"query": "café"}),
            ("search", {"query": ""}),
            ("search", '{"query": "q"}'),
            ("search", {"query": "q"}),
        ],
    ),
    (
        "reads: every status, the guard, the budget",
        {"as_of": CUTOFF, "guard": AnswerKeyGuard(), "max_reads": 10, "read_chars": 5},
        {},
        [
            fetch_reply(CUTOFF, page(content="0123456789")),
            fetch_reply(CUTOFF, page(content=" ")),
            fetch_reply(CUTOFF, page(status="failed", content=None, reason="blocked")),
            fetch_reply(CUTOFF, page(status="failed", content=None, reason="not_saved_at_as_of")),
            fetch_reply(CUTOFF, page(status="failed", content=None, reason="Some-Reason")),
            fetch_reply(CUTOFF, page(status="not_recent", content=None)),
            fetch_reply(CUTOFF, page(status="queued", content=None)),
            fetch_reply(CUTOFF, page(), page()),
            fetch_reply(CUTOFF, {**page(), "published": "2026-03-01"}),
        ],
        [
            ("read", {"url": A}),
            ("read", {"url": A}),
            ("read", {"url": GH}),
            ("read", {"url": A}),
            ("read", {"url": A}),
            ("read", {"url": A}),
            ("read", {"url": A}),
            ("read", {"url": A}),
            ("read", {"url": A}),
            ("read", {"url": A}),
            ("read", {"url": "ftp://example.com/a"}),
            ("browse", {"url": A}),
        ],
    ),
    (
        "errors as observations",
        {"as_of": CUTOFF, "max_searches": 9, "max_reads": 9},
        {},
        [
            no_response(),
            status(429, {"retry-after": "100000"}),
            status(503),
            status(503),
            status(400),
            HttpResponse(status=200, body=b"x"),
            no_response(),
            status(404),
        ],
        [
            ("search", {"query": "q"}),
            ("search", {"query": "q"}),
            ("search", {"query": "q"}),
            ("search", {"query": "q"}),
            ("read", {"url": A}),
            ("read", {"url": A}),
            ("read", {"url": A}),
        ],
    ),
    (
        "a search and a read with a rollout",
        {"as_of": CUTOFF, "rollout": RolloutTag("q-2", "r-2", "g-2")},
        {},
        [search_reply(CUTOFF, entry(A)), fetch_reply(CUTOFF, page())],
        [("search", {"query": "q"}), ("read", {"url": A})],
    ),
    (
        "a pinned client",
        {},
        {"pinned_as_of": CUTOFF},
        [search_reply(CUTOFF, entry(A), entry(B, "2026-03-01"), source="key")],
        [("search", {"query": "q"})],
    ),
    (
        "live",
        {"live": True, "max_results": 1},
        {},
        [search_reply(None, entry(A, "2026-03-01T14:00:00Z"), entry(B))],
        [("search", {"query": "q"})],
    ),
]


def _run_sync(ts_kwargs: dict[str, Any], client_kwargs: dict[str, Any], answers: list[HttpResponse], steps: list[Step]) -> tuple[list[str], object, list[bytes | None]]:
    transport = FakeTransport(*answers)
    ts = ToolSet(sync_client(transport, **client_kwargs), **ts_kwargs)
    outs = [ts.call(name, args) for name, args in steps]
    return outs, ts.stats(), [c.body for c in transport.calls]


async def _run_async(ts_kwargs: dict[str, Any], client_kwargs: dict[str, Any], answers: list[HttpResponse], steps: list[Step]) -> tuple[list[str], object, list[bytes | None]]:
    transport = FakeTransport(*answers)
    async with async_client(transport, **client_kwargs) as client:
        ts = AsyncToolSet(client, **ts_kwargs)
        outs = [await ts.call(name, args) for name, args in steps]
    return outs, ts.stats(), [c.body for c in transport.calls]


def _searched(call: Call) -> HttpResponse:
    return ok(search_body(merged=[entry(A)]))


class ParityTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_same_answers_give_byte_identical_observations(self) -> None:
        for name, ts_kwargs, client_kwargs, answers, steps in SCENARIOS:
            with self.subTest(name):
                sync_outs, sync_stats, sync_bodies = _run_sync(ts_kwargs, client_kwargs, answers, steps)
                async_outs, async_stats, async_bodies = await _run_async(ts_kwargs, client_kwargs, answers, steps)
                self.assertEqual(len(sync_outs), len(steps))
                self.assertEqual(async_outs, sync_outs)
                self.assertEqual([o.encode("utf-8") for o in async_outs], [o.encode("utf-8") for o in sync_outs])
                self.assertEqual(async_stats, sync_stats)
                self.assertEqual(async_bodies, sync_bodies)

    async def test_a_scenario_sends_a_rollout_on_a_read(self) -> None:
        # the body comparison above then covers the rollout on both calls
        bodies = [
            json.loads(b or b"{}")
            for _, ts_kwargs, client_kwargs, answers, steps in SCENARIOS
            if "rollout" in ts_kwargs
            for b in _run_sync(ts_kwargs, client_kwargs, answers, steps)[2]
        ]
        self.assertTrue(any("pages" in b and "rollout" in b for b in bodies))

    async def test_the_scenarios_cover_each_observation(self) -> None:
        # the table above is not vacuous: it reaches every status and message
        seen = set()
        for _, ts_kwargs, client_kwargs, answers, steps in SCENARIOS:
            outs, _, _ = _run_sync(ts_kwargs, client_kwargs, answers, steps)
            seen.update(outs)
        text = "\n".join(seen)
        for needle in (
            '"status":"ok"',
            '"status":"no_results"',
            '"status":"no_content"',
            '"status":"blocked"',
            '"error":"source excluded"',
            '"error":"budget exhausted"',
            '"error":"tool not available"',
            "invalid arguments: give query",
            "invalid arguments: give url",
            '"error":"read failed: somereason"',
            '"error":"not a page that a search returned"',
            '"error":"page status queued"',
            '"error":"unreadable response"',
            '"error":"transport error"',
            '"error":"rate limited"',
            '"error":"http 503"',
            '"error":"http 400"',
            '"error":"http 404"',
        ):
            with self.subTest(needle):
                self.assertIn(needle, text)

    async def test_what_stops_the_run_raises_in_both(self) -> None:
        rows: list[tuple[HttpResponse, _StoppingGate | None, type[JevlinError]]] = [
            (status(401), None, AuthError),
            (search_reply("2026-03-05T00:00:00Z"), None, SnapshotGuardError),
            (search_reply(CUTOFF), _StoppingGate(), _StopRun),  # the operator's own stop, from its gate
        ]
        for answer, gate, exc in rows:
            with self.subTest(exc.__name__):
                ts = ToolSet(sync_client(FakeTransport(answer), gate=gate), as_of=CUTOFF)
                with self.assertRaises(exc):
                    ts.search("q")
                async with async_client(FakeTransport(answer), gate=gate) as client:
                    ats = AsyncToolSet(client, as_of=CUTOFF)
                    with self.assertRaises(exc):
                        await ats.search("q")

    async def test_the_same_constructor_and_definitions(self) -> None:
        def shape(fn: Any) -> list[tuple[str, Any, Any]]:
            return [(p.name, p.kind, p.default) for p in inspect.signature(fn).parameters.values()]

        self.assertEqual(shape(AsyncToolSet.__init__), shape(ToolSet.__init__))
        async with async_client(FakeTransport()) as client:
            ats = AsyncToolSet(client, as_of=CUTOFF, max_results=4)
            ts = ToolSet(sync_client(FakeTransport()), as_of=CUTOFF, max_results=4)
            for style in ("openai", "anthropic", "mcp"):
                self.assertEqual(ats.definitions(style), ts.definitions(style))
        for name in ("call", "search", "read"):
            with self.subTest(name):
                self.assertTrue(inspect.iscoroutinefunction(getattr(AsyncToolSet, name)))


class ConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_concurrent_searches_with_one_left_send_exactly_one(self) -> None:
        transport = BlockingTransport(_searched)
        transport.release.set()
        async with async_client(transport) as client:
            ats = AsyncToolSet(client, as_of=CUTOFF, max_searches=1)
            outs = await asyncio.gather(ats.call("search", {"query": "a"}), ats.call("search", {"query": "b"}))
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(sorted(o.count("budget exhausted") for o in outs), [0, 1])
        self.assertEqual(ats.stats().searches, 1)

    async def test_the_lock_is_not_held_across_the_client_call(self) -> None:
        # two searches left: both are sent and in flight together (a lock held across the await would hold the
        # second until the first returned, and the first is held until release)
        transport = BlockingTransport(_searched)
        async with async_client(transport) as client:
            ats = AsyncToolSet(client, as_of=CUTOFF, max_searches=2)
            tasks = [asyncio.create_task(ats.search("a")), asyncio.create_task(ats.search("b"))]
            both = await asyncio.to_thread(transport.wait_for, lambda: transport.in_flight == 2, 3.0)
            transport.release.set()
            outs = await asyncio.gather(*tasks)
        self.assertTrue(both, "the second search was not sent while the first was in flight")
        self.assertEqual(sorted(str(o["search_id"]) for o in outs), ["s1", "s2"])

    async def test_two_concurrent_reads_are_in_flight_together(self) -> None:
        transport = BlockingTransport(lambda call: fetch_reply(CUTOFF, page()))
        async with async_client(transport) as client:
            ats = AsyncToolSet(client, as_of=CUTOFF, max_reads=2)
            tasks = [asyncio.create_task(ats.read(A)), asyncio.create_task(ats.read(B))]
            both = await asyncio.to_thread(transport.wait_for, lambda: transport.in_flight == 2, 3.0)
            transport.release.set()
            await asyncio.gather(*tasks)
        self.assertTrue(both)
        self.assertEqual(ats.stats().reads, 2)

    async def test_the_counter_lock_is_an_asyncio_lock(self) -> None:
        async with async_client(FakeTransport()) as client:
            self.assertIsInstance(AsyncToolSet(client, as_of=CUTOFF)._lock, asyncio.Lock)

    async def test_a_cancelled_search_still_counts(self) -> None:
        transport = BlockingTransport(_searched)
        client = async_client(transport)
        ats = AsyncToolSet(client, as_of=CUTOFF, max_searches=1)
        task = asyncio.create_task(ats.search("q"))
        self.assertTrue(await asyncio.to_thread(transport.wait_for, lambda: transport.in_flight == 1))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        transport.release.set()
        await client.aclose()
        self.assertEqual(ats.stats().searches, 1)


if __name__ == "__main__":
    unittest.main()
