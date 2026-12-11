"""RunBudget, the caps on calls and spend."""
import threading
import unittest
from collections.abc import Callable
from typing import Any

from jevlin import CallRecord, JevlinError
from jevlin.rl import BudgetUsage, CallCapReached, RunBudget, SpendCapReached
from tests.fakes import FakeSleep, FakeTransport, make_client, no_response, ok, search_body, status

WORST = {"search": 5000, "read": 2000}


def budget(**kwargs: object) -> RunBudget:
    args: dict[str, object] = {"max_searches": 2, "max_spend_micros": 10_000, "worst_case_micros": WORST}
    args.update(kwargs)
    return RunBudget(**args)  # type: ignore[arg-type]


def record(kind: str = "search", http_status: int | None = 200, cost: int | None = None, hit: bool | None = False) -> CallRecord:
    return CallRecord(kind, http_status, 1, None, cost, hit)


def call(b: RunBudget, rec: CallRecord) -> None:
    b.before(rec.kind)
    b.after(rec)


class CountRuleTests(unittest.TestCase):
    def test_a_third_search_passes_the_cap(self) -> None:
        b = budget()
        call(b, record())
        call(b, record())
        with self.assertRaises(CallCapReached) as cm:
            b.before("search")
        self.assertEqual((cm.exception.kind, cm.exception.used, cm.exception.cap), ("search", 2, 2))
        self.assertEqual(str(cm.exception), "CallCapReached kind=search used=2 cap=2")

    def test_cache_hits_are_not_counted(self) -> None:
        b = budget()
        call(b, record(hit=True))
        call(b, record(hit=True))
        b.before("search")  # allowed: the hits did not count
        self.assertEqual(b.snapshot().searches, 0)

    def test_4xx_refusals_are_not_counted(self) -> None:
        b = budget()
        call(b, record(http_status=429))
        call(b, record(http_status=400))
        b.before("search")
        self.assertEqual(b.snapshot().searches, 0)

    def test_5xx_and_no_response_are_counted(self) -> None:
        for name, http_status in (("500", 500), ("no response", None)):
            with self.subTest(name):
                b = budget()
                call(b, record(http_status=http_status))
                call(b, record(http_status=http_status))
                with self.assertRaises(CallCapReached):
                    b.before("search")

    def test_kinds_are_capped_apart(self) -> None:
        b = budget(max_searches=1, max_reads=1)
        call(b, record("search"))
        call(b, record("read"))
        with self.assertRaises(CallCapReached):
            b.before("read")
        self.assertEqual((b.snapshot().searches, b.snapshot().reads), (1, 1))

    def test_cap_zero_and_cap_none(self) -> None:
        with self.assertRaises(CallCapReached):
            budget(max_searches=0).before("search")
        b = RunBudget()
        for _ in range(50):
            call(b, record(cost=10**9))
        self.assertEqual(b.snapshot().searches, 50)


class SpendTests(unittest.TestCase):
    def test_spent_plus_the_worst_case_may_not_pass_the_cap(self) -> None:
        b = budget(max_searches=None)
        call(b, record(cost=4000))
        call(b, record(cost=4000))
        with self.assertRaises(SpendCapReached) as cm:
            b.before("search")  # 8,000 + 5,000 > 10,000
        self.assertEqual((cm.exception.spent_micros, cm.exception.worst_micros, cm.exception.cap_micros), (8000, 5000, 10000))
        b.before("read")  # 8,000 + 2,000 = 10,000: allowed

    def test_a_reported_cost_or_for_a_counted_attempt_the_worst_case(self) -> None:
        # a counted attempt with no int >= 0 cost adds the worst case (it may have been charged)
        rows: list[tuple[str, CallRecord, int]] = [
            ("a cost", record(cost=3), 3),
            ("a zero cost", record(cost=0), 0),
            ("no response, no cost", record(http_status=None, cost=None), 5000),
            ("a 5xx, no cost", record(http_status=503, cost=None), 5000),
            ("a 5xx with a cost", record(http_status=500, cost=7), 7),
            ("a 200 with no cost", record(cost=None), 5000),
            ("a negative cost", record(cost=-5), 5000),
            ("a bool is no cost", CallRecord("search", 200, 1, None, True, False), 5000),
            ("a read: its own worst case", record(kind="read", http_status=None), 2000),
            ("a cache hit with no cost", record(cost=None, hit=True), 0),
            ("a 4xx with no cost", record(http_status=429, cost=None), 0),
            ("a 4xx with a cost", record(http_status=402, cost=4), 4),
        ]
        for name, rec, spent in rows:
            with self.subTest(name):
                b = budget(max_searches=None, max_spend_micros=None)
                call(b, rec)
                self.assertEqual(b.snapshot().spent_micros, spent)

    def test_a_spend_cap_needs_real_bounds(self) -> None:
        # a spend cap with the default (zero) worst cases raises at construction
        bad: list[dict[str, Any]] = [
            {"max_spend_micros": 1},
            {"max_spend_micros": 1, "worst_case_micros": {"search": 5}},
            {"max_spend_micros": 1, "worst_case_micros": {"search": 5, "read": 0}},
            {"max_spend_micros": 0, "worst_case_micros": {"search": 0, "read": 5}},
            {"max_spend_micros": 1, "max_reads": 3, "worst_case_micros": {"search": 5}},
        ]
        for kwargs in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    RunBudget(**kwargs)
        # a kind capped at 0 calls needs no bound; without a spend cap, none is needed
        RunBudget(max_spend_micros=1, max_reads=0, worst_case_micros={"search": 5})
        RunBudget(max_spend_micros=1, max_searches=0, max_reads=0)
        RunBudget(max_searches=3)

    def test_a_charge_above_its_bound_is_an_overrun_and_stops_further_calls(self) -> None:
        b = budget(max_searches=None)
        call(b, record(cost=12_000))  # 5,000 reserved, 12,000 charged
        usage = b.snapshot()
        self.assertEqual((usage.spent_micros, usage.overrun_micros), (12_000, 7_000))
        with self.assertRaises(SpendCapReached):
            b.before("search")
        with self.assertRaises(SpendCapReached):
            b.before("read")
        # a charge within its bound is no overrun
        b = budget(max_searches=None)
        call(b, record(cost=5_000))
        self.assertEqual(b.snapshot().overrun_micros, 0)
        # through the client: RunBudget(max_spend_micros=1) with a bound of 1 and a charge of 2
        gate = RunBudget(max_spend_micros=1, worst_case_micros={"search": 1, "read": 1})
        transport = FakeTransport(ok(search_body(cost=2)), ok(search_body(cost=2)))
        client = make_client(transport, gate=gate)
        client.search("example query", as_of="2026-03-01T00:00:00Z")
        self.assertEqual((gate.snapshot().spent_micros, gate.snapshot().overrun_micros), (2, 1))
        with self.assertRaises(SpendCapReached):
            client.search("example query", as_of="2026-03-01T00:00:00Z")
        self.assertEqual(len(transport.calls), 1)

    def test_unpriced_failures_reach_the_spend_cap(self) -> None:
        # a spend cap of 10,000 with a 5,000 worst case stops after two unpriced attempts
        gate = RunBudget(max_spend_micros=10_000, worst_case_micros={"search": 5000, "read": 2000})
        transport = FakeTransport(*[no_response() if i % 2 else status(504) for i in range(20)])
        client = make_client(transport, gate=gate, sleep=FakeSleep())
        raised: list[str] = []
        for _ in range(10):
            try:
                client.search("example query", as_of="2026-03-01T00:00:00Z")
            except JevlinError as exc:
                raised.append(type(exc).__name__)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(gate.snapshot().spent_micros, 10_000)
        self.assertEqual(raised.count("SpendCapReached"), len(raised) - raised.index("SpendCapReached"))
        self.assertIn("SpendCapReached", raised)

    def test_the_worst_case_is_held_while_in_flight(self) -> None:
        b = budget(max_searches=None)
        b.before("search")
        b.before("search")  # 10,000 held
        with self.assertRaises(SpendCapReached) as cm:
            b.before("read")
        self.assertEqual(cm.exception.spent_micros, 10000)
        self.assertEqual(b.snapshot(), BudgetUsage(0, 0, 0, 2, 0, 10000))


class ReservationTests(unittest.TestCase):
    def test_two_threads_one_call_left_exactly_one_passes(self) -> None:
        for _ in range(20):
            b = budget(max_searches=1, max_spend_micros=None)
            barrier = threading.Barrier(2)
            results: list[str] = []
            lock = threading.Lock()

            def worker() -> None:
                barrier.wait()
                try:
                    b.before("search")
                    outcome = "passed"
                except CallCapReached:
                    outcome = "capped"
                with lock:
                    results.append(outcome)

            threads = [threading.Thread(target=worker) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
            self.assertEqual(sorted(results), ["capped", "passed"])

    def test_before_and_after_wait_while_another_thread_holds_the_lock(self) -> None:
        # deterministic. This thread holds the budget's lock; the worker, started through a
        # barrier, must not get through before() or after() until it is released (with the lock removed, it would)
        b = budget(max_searches=1, max_spend_micros=None)
        steps: list[tuple[str, Callable[[], None]]] = [("before", lambda: b.before("search")), ("after", lambda: b.after(record()))]
        for name, step in steps:
            with self.subTest(name):
                barrier = threading.Barrier(2)
                done = threading.Event()

                def worker() -> None:
                    barrier.wait()
                    step()
                    done.set()

                thread = threading.Thread(target=worker)
                with b._lock:
                    thread.start()
                    barrier.wait()
                    self.assertFalse(done.wait(0.3))  # still waiting for the lock
                thread.join(5)
                self.assertTrue(done.is_set())
        self.assertEqual(b.snapshot().searches, 1)

    def test_a_call_that_raised_still_releases_and_counts_by_its_record(self) -> None:
        b = budget()
        b.before("search")
        self.assertEqual(b.snapshot().in_flight_searches, 1)
        b.after(record(http_status=None))  # the attempt raised: no response
        usage = b.snapshot()
        self.assertEqual((usage.in_flight_searches, usage.in_flight_micros, usage.searches), (0, 0, 1))

    def test_after_without_a_reservation_is_a_value_error(self) -> None:
        b = budget()
        with self.assertRaises(ValueError):
            b.after(record())
        b.before("read")
        with self.assertRaises(ValueError):
            b.after(record("search"))  # the reservation is for a read
        b.after(record("read"))
        with self.assertRaises(ValueError):
            b.after(record("read"))
        self.assertEqual(b.snapshot(), BudgetUsage(0, 1, 2000, 0, 0, 0))  # the counted read reported no cost

    def test_a_refused_before_reserves_nothing(self) -> None:
        b = budget(max_searches=0)
        with self.assertRaises(CallCapReached):
            b.before("search")
        self.assertEqual(b.snapshot(), BudgetUsage(0, 0, 0, 0, 0, 0))


class ValidationTests(unittest.TestCase):
    def test_bad_caps_and_worst_cases(self) -> None:
        bad: list[dict[str, object]] = [
            {"max_searches": -1},
            {"max_searches": 1.5},
            {"max_searches": True},
            {"max_reads": "1"},
            {"max_spend_micros": -1},
            {"worst_case_micros": {"search": -1}},
            {"worst_case_micros": {"search": 1.5}},
            {"worst_case_micros": {"search": None}},
            {"worst_case_micros": {"write": 1}},
            {"worst_case_micros": [("search", 1)]},
        ]
        for kwargs in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    RunBudget(**kwargs)  # type: ignore[arg-type]
        b = RunBudget()
        for kind in ("write", "", None):
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError):
                    b.before(kind)  # type: ignore[arg-type]
        self.assertEqual(RunBudget(worst_case_micros={"read": 7}).snapshot(), BudgetUsage(0, 0, 0, 0, 0, 0))


class ClientTests(unittest.TestCase):
    def test_a_capped_client_stops_sending(self) -> None:
        b = RunBudget(max_searches=1)
        transport = FakeTransport(ok(search_body(as_of=None)), ok(search_body(as_of=None)))
        client = make_client(transport, gate=b)
        client.search("q")
        with self.assertRaises(CallCapReached):
            client.search("q")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(b.snapshot(), BudgetUsage(1, 0, 5000, 0, 0, 0))

    def test_each_attempt_is_counted_and_a_raised_call_is_released(self) -> None:
        b = RunBudget(max_searches=5)
        transport = FakeTransport(status(500), ok(search_body(as_of=None, cache_hit=True)), no_response())
        client = make_client(transport, FakeSleep(), gate=b)
        client.search("q")  # a 500 (counted) then a cache hit (not counted)
        with self.assertRaises(Exception):
            client.search("q")  # no response: counted, and released
        self.assertEqual(b.snapshot(), BudgetUsage(2, 0, 5000, 0, 0, 0))


if __name__ == "__main__":
    unittest.main()
