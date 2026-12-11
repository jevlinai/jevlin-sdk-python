"""AccountLimiter, and that it is opt-in: a default Client never takes a slot."""
import gc
import sys
import threading
import unittest
from unittest import mock

import jevlin.rl
from jevlin.rl import AccountLimiter
from tests.fakes import FakeTransport, make_client, ok, search_body


class FakeClock:
    """A monotonic clock under the test's control; `sleep` advances it."""

    def __init__(self, now: float = 100.0) -> None:
        self.now = now
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def limiter(clock: FakeClock, min_interval_s: float = 1.0) -> AccountLimiter:
    return AccountLimiter(min_interval_s, clock=clock, sleep=clock.sleep)


class SpacingTests(unittest.TestCase):
    def test_a_call_starts_min_interval_after_the_last_one_ended(self) -> None:
        clock = FakeClock()
        lim = limiter(clock)
        with lim.slot("search"):
            pass
        clock.now += 0.2
        with lim.slot("search"):
            pass
        self.assertEqual(len(clock.slept), 1)
        self.assertAlmostEqual(clock.slept[0], 0.8)
        self.assertEqual(len(lim.waits), 1)
        self.assertEqual(lim.waits[0][0], "search")
        self.assertAlmostEqual(lim.waits[0][1], 0.8)

    def test_the_first_call_and_the_other_bucket_do_not_wait(self) -> None:
        clock = FakeClock()
        lim = limiter(clock)
        with lim.slot("search"):
            pass
        with lim.slot("read"):
            pass
        self.assertEqual(clock.slept, [])
        clock.now += 5
        with lim.slot("search"):
            pass
        self.assertEqual(clock.slept, [])

    def test_the_spacing_counts_from_the_end_of_the_call(self) -> None:
        clock = FakeClock()
        lim = limiter(clock, 2.0)
        with lim.slot("read"):
            clock.now += 10  # a long call
        clock.now += 0.5
        with lim.slot("read"):
            pass
        self.assertEqual(clock.slept, [1.5])

    def test_a_clock_that_went_backwards_sleeps_at_most_min_interval(self) -> None:
        clock = FakeClock(1000.0)
        lim = limiter(clock, 3.0)
        with lim.slot("search"):
            pass
        clock.now = 10.0  # went back by 990 s: the raw wait would be 993 s
        with lim.slot("search"):
            pass
        self.assertEqual(clock.slept, [3.0])

    def test_an_exception_inside_the_slot_still_sets_the_end(self) -> None:
        clock = FakeClock()
        lim = limiter(clock)
        with self.assertRaises(RuntimeError):
            with lim.slot("search"):
                clock.now += 7
                raise RuntimeError("the call failed")
        clock.now += 0.25
        with lim.slot("search"):
            pass
        self.assertEqual(clock.slept, [0.75])  # from the failed call's end, not its start

    def test_waits_keeps_the_last_thousand(self) -> None:
        clock = FakeClock()
        lim = limiter(clock)
        for _ in range(1201):
            with lim.slot("search"):
                pass
        self.assertEqual(len(clock.slept), 1200)
        self.assertEqual(len(lim.waits), 1000)
        self.assertEqual(lim.waits.maxlen, 1000)

    def test_an_unknown_bucket_is_a_value_error(self) -> None:
        lim = limiter(FakeClock())
        for bucket in ("write", "", "SEARCH", None, 1):
            with self.subTest(bucket=bucket):
                with self.assertRaises(ValueError):
                    with lim.slot(bucket):  # type: ignore[arg-type]
                        pass


class ValidationTests(unittest.TestCase):
    def test_min_interval_must_be_finite_and_in_range(self) -> None:
        for bad in (float("nan"), float("inf"), float("-inf"), 0.5, 0.0, -1, 3601, 3600.5, 10**400, True, "1", None):
            with self.subTest(value=repr(bad)[:12]):
                with self.assertRaises(ValueError):
                    AccountLimiter(bad)  # type: ignore[arg-type]
        for good in (1, 1.0, 1.5, 3600, 3600.0):
            with self.subTest(value=good):
                self.assertEqual(AccountLimiter(good).min_interval_s, float(good))

    def test_the_interval_is_read_only_and_bounds_the_wait(self) -> None:
        # a later assignment cannot lift the sleep bound
        clock = FakeClock()
        lim = limiter(clock, 2.0)
        with self.assertRaises(AttributeError):
            setattr(lim, "min_interval_s", 100_000_000)
        self.assertEqual(lim.min_interval_s, 2.0)
        with lim.slot("search"):
            pass
        with lim.slot("search"):
            pass
        self.assertEqual(clock.slept, [2.0])

    def test_no_global_limiter(self) -> None:
        for name, module in list(sys.modules.items()):
            if name == "jevlin" or name.startswith("jevlin."):
                for attr, value in vars(module).items():
                    with self.subTest(module=name, attr=attr):
                        self.assertNotIsInstance(value, AccountLimiter)
        self.assertFalse(hasattr(jevlin.rl, "ACCOUNT_LIMITER"))


class ThreadTests(unittest.TestCase):
    def test_two_threads_in_one_bucket_never_overlap(self) -> None:
        clock = FakeClock()
        lim = AccountLimiter(1.0, clock=clock, sleep=lambda s: None)
        inside = 0
        most = 0
        guard = threading.Lock()
        first_in = threading.Event()
        release = threading.Event()
        barrier = threading.Barrier(2)
        order: list[str] = []

        def worker(name: str) -> None:
            nonlocal inside, most
            barrier.wait()
            with lim.slot("search"):
                with guard:
                    inside += 1
                    most = max(most, inside)
                    order.append(f"enter:{name}")
                first_in.set()
                release.wait(5)
                with guard:
                    inside -= 1
                    order.append(f"exit:{name}")

        threads = [threading.Thread(target=worker, args=(n,)) for n in ("a", "b")]
        for t in threads:
            t.start()
        self.assertTrue(first_in.wait(5))
        # one thread is inside and holds the lock; the other cannot enter until it leaves
        self.assertFalse(lim._locks["search"].acquire(blocking=False))
        with guard:
            self.assertEqual(inside, 1)
        release.set()
        for t in threads:
            t.join(5)
        self.assertEqual(most, 1)
        self.assertEqual(len(order), 4)
        self.assertTrue(order[0].startswith("enter:") and order[1].startswith("exit:"))


class OptInTests(unittest.TestCase):
    def test_a_default_client_takes_no_slot(self) -> None:
        # nothing in the core uses the limiter unless a caller passes limiter=
        gc.collect()
        before = sum(1 for o in gc.get_objects() if isinstance(o, AccountLimiter))
        with mock.patch.object(AccountLimiter, "__init__", side_effect=AssertionError("built")) as built, mock.patch.object(
            AccountLimiter, "slot", side_effect=AssertionError("slot taken")
        ) as slot:
            transport = FakeTransport(ok(search_body(as_of=None)))
            client = make_client(transport)
            client.search("q")
        # no limiter was built, so no limiter lock exists to be taken; the client's own limiter is the null one
        self.assertEqual((built.call_count, slot.call_count, len(transport.calls)), (0, 0, 1))
        self.assertEqual(type(getattr(client, "_limiter")).__name__, "_NullLimiter")
        gc.collect()
        self.assertEqual(sum(1 for o in gc.get_objects() if isinstance(o, AccountLimiter)), before)

    def test_a_client_given_the_limiter_uses_it(self) -> None:
        clock = FakeClock()
        lim = limiter(clock)
        transport = FakeTransport(ok(search_body(as_of=None)), ok(search_body(as_of=None)))
        client = make_client(transport, limiter=lim)
        client.search("q")
        clock.now += 0.4
        client.search("q")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual([b for b, _ in lim.waits], ["search"])
        self.assertAlmostEqual(clock.slept[0], 0.6)


if __name__ == "__main__":
    unittest.main()
