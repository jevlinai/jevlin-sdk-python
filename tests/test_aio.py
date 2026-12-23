"""AsyncClient: its own pool bounds the calls in flight, a cancelled call still reaches the gate,
closing refuses new calls, and its repr shows no key."""
import asyncio
import concurrent.futures
import inspect
import os
import threading
import unittest
from collections.abc import Awaitable, Callable
from typing import Any
from unittest import mock

import jevlin
from jevlin import DEFAULT_BASE_URL, AsyncClient, Client, ConfigError, Limits, Rollouts, Secret, Traces
from jevlin.aio import AsyncLimits, AsyncRollouts, AsyncRunKeys, AsyncTraces
from jevlin.client import Client as CoreClient
from jevlin.rl import RunBudget
from jevlin.run_keys import RunKeys
from tests.fakes import (
    BASE_URL,
    CUTOFF,
    SENTINEL,
    Call,
    FakeSleep,
    FakeTransport,
    RecorderGate,
    has_part,
    ok,
    search_body,
)
from tests.run_key_fixtures import RUN_KEY_ID, echo_created, leaked, listing, revoked, run_key_entry
from tests.tool_fixtures import BlockingTransport, async_client


def _searched(call: Call) -> jevlin.HttpResponse:
    return ok(search_body())


class ConstructionTests(unittest.TestCase):
    def test_max_concurrency_is_an_int_from_1_to_64(self) -> None:
        for bad in (0, 65, -1, True, 4.0, "4", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    AsyncClient(BASE_URL, Secret(SENTINEL), max_concurrency=bad)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    AsyncClient.from_client(Client(BASE_URL, Secret(SENTINEL)), max_concurrency=bad)  # type: ignore[arg-type]
        for good in (1, 64):
            with self.subTest(good=good):
                self.assertEqual(AsyncClient(BASE_URL, Secret(SENTINEL), max_concurrency=good).max_concurrency, good)

    def test_the_pool_is_its_own_with_max_concurrency_threads(self) -> None:
        client = AsyncClient(BASE_URL, Secret(SENTINEL), max_concurrency=3)
        self.assertIsInstance(client._executor, concurrent.futures.ThreadPoolExecutor)
        self.assertEqual(client._executor._max_workers, 3)
        self.assertEqual(client._executor._thread_name_prefix, "jevlin")

    def test_the_constructor_has_the_clients_parameters_and_defaults(self) -> None:
        def described(fn: Callable[..., object]) -> dict[str, tuple[object, object, object]]:
            return {
                p.name: (p.kind, p.default, p.annotation) for p in inspect.signature(fn).parameters.values()
            }

        mine = described(AsyncClient.__init__)
        theirs = described(Client.__init__)
        extra = mine.pop("max_concurrency")
        self.assertEqual(extra, (inspect.Parameter.KEYWORD_ONLY, 8, int))
        self.assertEqual(mine, theirs)  # the same names, kinds, defaults and annotations, in the same order
        self.assertEqual(list(mine), list(theirs))

    def test_every_parameter_reaches_the_sync_client(self) -> None:
        key = Secret(SENTINEL)
        given: dict[str, Any] = {
            name: object() for name in inspect.signature(Client.__init__).parameters if name not in ("self", "key")
        }
        with mock.patch("jevlin.aio.Client") as built:
            AsyncClient(key=key, **given)
        built.assert_called_once()
        args, kwargs = built.call_args
        bound = inspect.signature(Client.__init__).bind(None, *args, **kwargs).arguments
        self.assertIs(bound.pop("key"), key)
        bound.pop("self")
        self.assertEqual(bound.keys(), given.keys())
        for name, value in given.items():
            with self.subTest(name):
                self.assertIs(bound[name], value)

    def test_no_key_reads_jevlin_api_key_and_the_default_base_url(self) -> None:
        transport = FakeTransport(ok(search_body(as_of=None)))
        with mock.patch.dict(os.environ, {"JEVLIN_API_KEY": SENTINEL}):
            client = AsyncClient(transport=transport, sleep=FakeSleep())
        asyncio.run(client.search("q"))
        asyncio.run(client.aclose())
        call = transport.calls[0]
        self.assertTrue(call.url.startswith(DEFAULT_BASE_URL + "/"), call.url)
        self.assertEqual(call.headers["Authorization"], "Bearer " + SENTINEL)

    def test_no_key_and_no_variable_is_a_config_error_without_the_key(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "JEVLIN_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ConfigError) as cm:
                AsyncClient()
        self.assertFalse(has_part(str(cm.exception) + repr(cm.exception)))

    def test_the_client_kwargs_reach_the_sync_client(self) -> None:
        transport = FakeTransport()
        client = AsyncClient(BASE_URL, Secret(SENTINEL), transport=transport, pinned_as_of=CUTOFF)
        self.assertIsInstance(client._client, CoreClient)
        self.assertIs(client._client.transport, transport)
        self.assertIsNotNone(client._client._pinned_as_of)

    def test_from_client_wraps_the_same_client(self) -> None:
        sync = Client(BASE_URL, Secret(SENTINEL))
        self.assertIs(AsyncClient.from_client(sync)._client, sync)
        with self.assertRaises(ValueError):
            AsyncClient.from_client(object())  # type: ignore[arg-type]

    def test_a_string_key_is_refused_and_not_kept(self) -> None:
        with self.assertRaises(ValueError) as cm:
            AsyncClient(BASE_URL, SENTINEL)  # type: ignore[arg-type]
        self.assertFalse(has_part(str(cm.exception)))

    def test_repr_shows_no_key(self) -> None:
        client = AsyncClient(BASE_URL, Secret(SENTINEL), max_concurrency=4)
        text = repr(client)
        self.assertIn("<redacted>", text)
        self.assertIn("max_concurrency=4", text)
        self.assertFalse(has_part(text))
        self.assertFalse(has_part(repr(client.run_keys)))

    def test_the_package_exports_it(self) -> None:
        self.assertIs(jevlin.AsyncClient, AsyncClient)
        self.assertIn("AsyncClient", jevlin.__all__)

    def test_each_call_has_the_sync_methods_parameters(self) -> None:
        pairs: list[tuple[str, Callable[..., object], Callable[..., object]]] = [
            ("search", AsyncClient.search, Client.search),
            ("fetch", AsyncClient.fetch, Client.fetch),
            ("mint", AsyncRunKeys.mint, RunKeys.mint),
            ("list", AsyncRunKeys.list, RunKeys.list),
            ("revoke", AsyncRunKeys.revoke, RunKeys.revoke),
        ]
        for name, a, s in pairs:
            with self.subTest(name):
                self.assertTrue(inspect.iscoroutinefunction(a))
                pa = [(p.name, p.kind, p.default) for p in inspect.signature(a).parameters.values()]
                ps = [(p.name, p.kind, p.default) for p in inspect.signature(s).parameters.values()]
                self.assertEqual(pa, ps)


class ForwardingTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_argument_reaches_the_sync_method(self) -> None:
        # each parameter of the synchronous method gets its own object, never a default; the method is replaced by
        # a recorder, which must receive exactly those objects and no others
        rows: list[tuple[str, Any, Callable[[AsyncClient], Callable[..., Awaitable[object]]]]] = [
            ("search", Client, lambda c: c.search),
            ("fetch", Client, lambda c: c.fetch),
            ("mint", RunKeys, lambda c: c.run_keys.mint),
            ("list", RunKeys, lambda c: c.run_keys.list),
            ("revoke", RunKeys, lambda c: c.run_keys.revoke),
        ]
        for name, owner, method in rows:
            with self.subTest(name):
                signature = inspect.signature(getattr(owner, name))
                given: dict[str, object] = {}
                positional: list[object] = []
                keywords: dict[str, object] = {}
                for parameter in list(signature.parameters.values())[1:]:  # after self
                    value = object()
                    given[parameter.name] = value
                    if parameter.kind is inspect.Parameter.KEYWORD_ONLY:
                        keywords[parameter.name] = value
                    else:
                        positional.append(value)
                client = AsyncClient(BASE_URL, Secret(SENTINEL), transport=FakeTransport(), sleep=FakeSleep())
                try:
                    with mock.patch.object(owner, name, autospec=True) as recorder:
                        await method(client)(*positional, **keywords)
                finally:
                    await client.aclose()
                recorder.assert_called_once()
                bound = signature.bind(*recorder.call_args.args, **recorder.call_args.kwargs).arguments
                bound.pop("self")
                self.assertEqual(list(bound), list(given))
                for key, value in given.items():
                    self.assertIs(bound[key], value, key)


class CallTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_and_fetch_run_the_sync_calls(self) -> None:
        transport = FakeTransport(ok(search_body()))
        async with async_client(transport) as client:
            result = await client.search("q", as_of=CUTOFF, max_results=3)
        self.assertEqual(result.request_id, "req-0001")
        self.assertEqual(transport.calls[0].json(), {"query": "q", "as_of": CUTOFF, "max_results": 3})

    async def test_calls_run_in_the_pools_threads_not_the_loops(self) -> None:
        names: list[str] = []

        def respond(call: Call) -> jevlin.HttpResponse:
            names.append(threading.current_thread().name)
            return ok(search_body())

        transport = BlockingTransport(respond)
        transport.release.set()
        async with async_client(transport) as client:
            await client.search("q", as_of=CUTOFF)
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith("jevlin"), names[0])

    async def test_20_searches_with_max_concurrency_4_never_have_more_than_4_in_flight(self) -> None:
        transport = BlockingTransport(_searched)
        client = async_client(transport, max_concurrency=4)
        tasks = [asyncio.create_task(client.search(f"q{i}", as_of=CUTOFF)) for i in range(20)]
        reached = await asyncio.to_thread(transport.wait_for, lambda: transport.in_flight == 4)
        self.assertTrue(reached, "four calls were never in flight together")
        # the four threads are held: give a fifth every chance to start (it would, with a larger pool)
        await asyncio.sleep(0.2)
        self.assertEqual(transport.peak, 4)
        transport.release.set()
        results = await asyncio.gather(*tasks)
        await client.aclose()
        self.assertEqual(len(results), 20)
        self.assertEqual(len(transport.calls), 20)
        self.assertEqual(transport.peak, 4)

    async def test_a_cancelled_search_still_reaches_the_gate(self) -> None:
        gate = RecorderGate()
        transport = BlockingTransport(_searched)
        client = async_client(transport, gate=gate)
        task = asyncio.create_task(client.search("q", as_of=CUTOFF))
        self.assertTrue(await asyncio.to_thread(transport.wait_for, lambda: transport.in_flight == 1))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(gate.records, [])  # still in flight in its thread
        transport.release.set()
        await client.aclose()  # waits for the call to end
        self.assertEqual(gate.before_kinds, ["search"])
        self.assertEqual(len(gate.records), 1)
        self.assertEqual(gate.records[0].http_status, 200)

    async def test_a_call_cancelled_while_it_waits_for_a_thread_is_never_sent(self) -> None:
        gate = RecorderGate()
        transport = BlockingTransport(_searched)
        client = async_client(transport, max_concurrency=1, gate=gate)
        first = asyncio.create_task(client.search("q1", as_of=CUTOFF))
        self.assertTrue(await asyncio.to_thread(transport.wait_for, lambda: transport.in_flight == 1))
        queued = asyncio.create_task(client.search("q2", as_of=CUTOFF))
        await asyncio.sleep(0)  # submitted to the pool, waiting for its one thread
        self.assertEqual(client._executor._work_queue.qsize(), 1)
        queued.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await queued
        transport.release.set()
        await first
        await client.aclose()
        self.assertEqual([c.json()["query"] for c in transport.calls], ["q1"])
        self.assertEqual(gate.before_kinds, ["search"])

    async def test_a_cancelled_search_is_counted_by_a_run_budget(self) -> None:
        budget = RunBudget(max_searches=5)
        transport = BlockingTransport(_searched)
        client = async_client(transport, gate=budget)
        task = asyncio.create_task(client.search("q", as_of=CUTOFF))
        self.assertTrue(await asyncio.to_thread(transport.wait_for, lambda: transport.in_flight == 1))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        transport.release.set()
        await client.aclose()
        usage = budget.snapshot()
        self.assertEqual((usage.searches, usage.in_flight_searches), (1, 0))

    async def test_a_call_after_aclose_raises(self) -> None:
        transport = FakeTransport(ok(search_body()))
        client = async_client(transport)
        await client.aclose()
        self.assertTrue(client.closed)
        calls: list[Callable[[], Awaitable[object]]] = [
            lambda: client.search("q", as_of=CUTOFF),
            lambda: client.fetch(["https://example.com/a"], as_of=CUTOFF),
            lambda: client.run_keys.list(),
        ]
        for call in calls:
            with self.assertRaises(RuntimeError) as cm:
                await call()
            self.assertEqual(str(cm.exception), "AsyncClient is closed")
        self.assertEqual(transport.calls, [])
        await client.aclose()  # again: safe

    async def test_a_call_while_aclose_waits_is_refused(self) -> None:
        transport = BlockingTransport(_searched)
        client = async_client(transport)
        first = asyncio.create_task(client.search("q", as_of=CUTOFF))
        self.assertTrue(await asyncio.to_thread(transport.wait_for, lambda: transport.in_flight == 1))
        closing = asyncio.create_task(client.aclose())
        await asyncio.sleep(0)  # aclose has marked the client closed and is waiting for the call in flight
        self.assertFalse(closing.done())
        with self.assertRaises(RuntimeError) as cm:
            await client.search("q2", as_of=CUTOFF)
        self.assertEqual(str(cm.exception), "AsyncClient is closed")
        transport.release.set()
        await closing
        await first
        self.assertEqual(len(transport.calls), 1)

    async def test_aclose_waits_for_a_call_in_flight(self) -> None:
        transport = BlockingTransport(_searched)
        client = async_client(transport)
        first = asyncio.create_task(client.search("q", as_of=CUTOFF))
        self.assertTrue(await asyncio.to_thread(transport.wait_for, lambda: transport.in_flight == 1))
        closing = asyncio.create_task(client.aclose())
        await asyncio.sleep(0.3)
        self.assertFalse(closing.done())  # still waiting: the call has not ended
        transport.release.set()
        await closing
        await first

    async def test_async_with_closes_and_waits_for_calls_in_flight(self) -> None:
        transport = BlockingTransport(_searched)
        async with async_client(transport) as client:
            task = asyncio.create_task(client.search("q", as_of=CUTOFF))
            self.assertTrue(await asyncio.to_thread(transport.wait_for, lambda: transport.in_flight == 1))
            transport.release.set()
        self.assertTrue(client.closed)
        self.assertEqual(transport.finished, 1)
        self.assertEqual((await task).request_id, "req-0001")
        with self.assertRaises(RuntimeError):
            async with client:
                pass

    async def test_run_keys_list_revoke_and_mint(self) -> None:
        transport = FakeTransport(listing(run_key_entry()), revoked(), echo_created)
        async with async_client(transport) as client:
            keys = await client.run_keys.list()
            gone = await client.run_keys.revoke(RUN_KEY_ID)
            minted = await client.run_keys.mint(
                as_of=CUTOFF, expires_at="2026-12-21T00:00:00Z", budget={"searches": 1}, return_secret=True
            )
        self.assertEqual([k.id for k in keys], [RUN_KEY_ID])
        self.assertEqual(gone, RUN_KEY_ID)
        self.assertIsNotNone(minted.secret)
        self.assertEqual(minted.info.id, RUN_KEY_ID)
        self.assertEqual([c.method for c in transport.calls], ["GET", "DELETE", "POST"])
        self.assertEqual(leaked(repr(minted)), [])

_ROLLOUT = {"question_id": "q", "rollout_id": "r"}
# every coroutine that stands for a synchronous method: (the sync path, the async one's class, arguments to give)
_TWINS: tuple[tuple[str, type[object], dict[str, Any]], ...] = (
    ("rollouts.put_outcome", AsyncRollouts, {**_ROLLOUT, "answer": 1, "outcome": 2}),
    ("rollouts.delete_outcomes", AsyncRollouts, {}),
    ("rollouts.summary", AsyncRollouts, {}),
    ("rollouts.export", AsyncRollouts, {}),
    ("rollouts.create_managed", AsyncRollouts, {**_ROLLOUT, "arm": "a", "as_of": CUTOFF, "max_searches": 1, "max_reads": 1}),
    ("rollouts.delete_managed", AsyncRollouts, {"rollout_handle": "rh"}),
    ("traces.list", AsyncTraces, {}),
    ("traces.get", AsyncTraces, {"trace_id": "t"}),
    ("limits.get", AsyncLimits, {}),
    ("limits.set", AsyncLimits, {}),
    ("run_keys.mint", AsyncRunKeys, {"as_of": CUTOFF, "expires_at": CUTOFF, "budget": {}}),
    ("run_keys.list", AsyncRunKeys, {}),
    ("run_keys.revoke", AsyncRunKeys, {"run_key_id": "k"}),
    ("account", AsyncClient, {}),
    ("fast_sets", AsyncClient, {}),
    ("feedback", AsyncClient, {"trace_id": "t", "events": []}),
)
_SYNC: dict[type[object], type[object]] = {
    AsyncRollouts: Rollouts, AsyncTraces: Traces, AsyncLimits: Limits, AsyncRunKeys: RunKeys, AsyncClient: Client,
}  # fmt: skip


def _twin(client: AsyncClient, path: str) -> Callable[..., Awaitable[Any]]:
    target: Any = client
    for part in path.split("."):
        target = getattr(target, part)
    found: Callable[..., Awaitable[Any]] = target
    return found


class TwinTests(unittest.IsolatedAsyncioTestCase):
    def test_every_twin_has_the_sync_methods_parameters(self) -> None:
        def described(fn: Callable[..., object]) -> list[tuple[str, object, object, object]]:
            return [(p.name, p.kind, p.default, p.annotation) for p in inspect.signature(fn).parameters.values()]

        for path, owner, _ in _TWINS:
            name = path.split(".")[-1]
            with self.subTest(path):
                self.assertEqual(described(getattr(owner, name)), described(getattr(_SYNC[owner], name)))

    async def test_every_twin_runs_the_sync_method_in_the_pool_with_every_argument(self) -> None:
        for path, owner, args in _TWINS:
            ran: list[tuple[str, dict[str, object]]] = []
            method = getattr(_SYNC[owner], path.split(".")[-1])
            signature = inspect.signature(method)

            def record(this: object, *a: object, **k: object) -> None:
                given = signature.bind(this, *a, **k).arguments
                given.pop("self")
                ran.append((threading.current_thread().name, given))

            # one argument at a time beyond the required ones: what is left out stays at its default
            optional = [p.name for p in signature.parameters.values() if p.default is not p.empty]
            with mock.patch.object(_SYNC[owner], path.split(".")[-1], record):
                async with async_client(FakeTransport()) as client:
                    for name in (None, *optional):
                        given = dict(args) if name is None else {**args, name: name}
                        ran.clear()
                        await _twin(client, path)(**given)
                        with self.subTest(path, argument=name):
                            thread, got = ran[0]
                            self.assertTrue(thread.startswith("jevlin"), thread)
                            defaults = {p: signature.parameters[p].default for p in optional}
                            self.assertEqual({**defaults, **got}, {**defaults, **given})

    async def test_every_twin_refuses_a_closed_client(self) -> None:
        transport = FakeTransport()
        client = async_client(transport)
        await client.aclose()
        for path, _, args in _TWINS:
            with self.subTest(path), self.assertRaises(RuntimeError):
                await _twin(client, path)(**args)
        self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
