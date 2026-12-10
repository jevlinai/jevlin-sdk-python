"""Retry-After parsing, waits, totals, the 5xx rule, policy construction."""
import math
import unittest
from collections.abc import Mapping
from typing import Any

from jevlin import (
    Client,
    RateLimitExhausted,
    RateLimited,
    RetryAfterTooLong,
    RetryPolicy,
    Secret,
    ServerError,
    TransportError,
    parse_retry_after,
)
from jevlin.guard import DatedGuard
from tests.fakes import (
    CUTOFF,
    SENTINEL,
    FakeSleep,
    FakeTransport,
    RecorderGate,
    RecorderLimiter,
    make_client,
    no_response,
    ok,
    search_body,
    status,
)

POLICY = RetryPolicy(base_wait_s=2, max_backoff_s=30, max_retry_after_s=300, max_total_wait_s=600)

# header, parsed, sleeps (None: raises RetryAfterTooLong)
ROWS: list[tuple[str | None, float | None, list[float] | None]] = [
    ("5", 5.0, [5.0]),
    ("1", 1.0, [2.0]),
    ("0", 0.0, [2.0]),
    ("90", 90.0, [90.0]),
    ("300", 300.0, [300.0]),
    ("301", 301.0, None),
    ("nan", None, [2.0]),
    ("NaN", None, [2.0]),
    ("NAN", None, [2.0]),
    ("inf", None, [2.0]),
    ("Infinity", None, [2.0]),
    ("-inf", None, [2.0]),
    ("-5", None, [2.0]),
    ("-0", None, [2.0]),
    ("+5", None, [2.0]),
    ("1.5", None, [2.0]),
    ("1e3", None, [2.0]),
    ("0x10", None, [2.0]),
    ("5s", None, [2.0]),
    ("Wed, 21 Oct 2026 07:28:00 GMT", None, [2.0]),
    ("", None, [2.0]),
    ("   ", None, [2.0]),
    (None, None, [2.0]),
    ("٣", None, [2.0]),
    ("9999999999", None, [2.0]),
    ("\u00a05", None, [2.0]),  # only ASCII whitespace is stripped
    ("5\u00a0", None, [2.0]),
    ("\u20035", None, [2.0]),
    (" 7 ", 7.0, [7.0]),
]


class ParseTests(unittest.TestCase):
    def test_parse_retry_after_table(self) -> None:
        for header, parsed, _ in ROWS:
            with self.subTest(header=header):
                self.assertEqual(parse_retry_after(header), parsed)

    def test_wait_for_each_header(self) -> None:
        for header, _, sleeps in ROWS:
            with self.subTest(header=header):
                headers: dict[str, str] = {} if header is None else {"Retry-After": header}
                transport = FakeTransport(status(429, headers), ok(search_body(as_of=None)))
                sleep = FakeSleep()
                client = make_client(transport, sleep, POLICY)
                if sleeps is None:
                    with self.assertRaises(RetryAfterTooLong) as cm:
                        client.search("example query")
                    self.assertEqual(cm.exception.retry_after_s, 301.0)
                    self.assertEqual(cm.exception.ceiling_s, 300.0)
                    self.assertEqual(sleep.calls, [])
                    self.assertEqual(len(transport.calls), 1)
                else:
                    client.search("example query")
                    self.assertEqual(sleep.calls, sleeps)
                    self.assertEqual(len(transport.calls), 2)

    def test_unusable_header_steps_two_four_eight_sixteen_thirty_thirty(self) -> None:
        transport = FakeTransport(*[status(429, {"Retry-After": "nan"}) for _ in range(6)], ok(search_body(as_of=None)))
        sleep = FakeSleep()
        make_client(transport, sleep, POLICY).search("example query")
        self.assertEqual(sleep.calls, [2.0, 4.0, 8.0, 16.0, 30.0, 30.0])
        for s in sleep.calls:
            self.assertTrue(math.isfinite(s))
            self.assertGreaterEqual(s, 0)
            self.assertLessEqual(s, POLICY.max_retry_after_s)

    def test_a_valid_header_floors_at_the_backoff_step(self) -> None:
        # after two sleeps the step is 8: a Retry-After of 3 waits 8
        transport = FakeTransport(
            status(429, {"Retry-After": "nan"}),
            status(429, {"Retry-After": "nan"}),
            status(429, {"Retry-After": "3"}),
            ok(search_body(as_of=None)),
        )
        sleep = FakeSleep()
        make_client(transport, sleep, POLICY).search("example query")
        self.assertEqual(sleep.calls, [2.0, 4.0, 8.0])

    def test_exception_hierarchy(self) -> None:
        self.assertTrue(issubclass(RetryAfterTooLong, RateLimited))
        self.assertTrue(issubclass(RateLimitExhausted, RateLimited))


class TotalsTests(unittest.TestCase):
    def test_three_long_429s_exhaust_the_total_on_the_third(self) -> None:
        transport = FakeTransport(*[status(429, {"Retry-After": "200"}) for _ in range(3)])
        sleep = FakeSleep()
        client = make_client(transport, sleep, RetryPolicy(max_total_wait_s=500))
        with self.assertRaises(RateLimitExhausted) as cm:
            client.search("example query")
        self.assertEqual(sleep.calls, [200.0, 200.0])
        self.assertEqual(cm.exception.waited_s, 400.0)
        self.assertEqual(len(transport.calls), 3)

    def test_a_429_at_590_that_does_not_fit_raises_without_sleeping(self) -> None:
        transport = FakeTransport(
            status(429, {"Retry-After": "300"}),
            status(429, {"Retry-After": "290"}),
            status(429, {"Retry-After": "20"}),
        )
        sleep = FakeSleep()
        with self.assertRaises(RateLimitExhausted) as cm:
            make_client(transport, sleep, POLICY).search("example query")
        self.assertEqual(sleep.calls, [300.0, 290.0])
        self.assertEqual(cm.exception.waited_s, 590.0)

    def test_the_5xx_wait_counts_toward_the_total(self) -> None:
        transport = FakeTransport(
            status(503, {"Retry-After": "300"}),
            status(429, {"Retry-After": "300"}),
            status(429, {"Retry-After": "10"}),
        )
        sleep = FakeSleep()
        with self.assertRaises(RateLimitExhausted) as cm:
            make_client(transport, sleep, POLICY).search("example query")
        self.assertEqual(sleep.calls, [300.0, 300.0])
        self.assertEqual(cm.exception.waited_s, 600.0)

    def test_every_sleep_counts_toward_the_backoff_exponent(self) -> None:
        transport = FakeTransport(status(503), status(429), ok(search_body(as_of=None)))
        sleep = FakeSleep()
        make_client(transport, sleep, POLICY).search("example query")
        self.assertEqual(sleep.calls, [2.0, 4.0])


class ServerErrorTests(unittest.TestCase):
    def test_503_once_then_200_retries_after_the_backoff_step(self) -> None:
        transport = FakeTransport(status(503), ok(search_body(as_of=None)))
        sleep = FakeSleep()
        make_client(transport, sleep, POLICY).search("example query")
        self.assertEqual(sleep.calls, [2.0])
        self.assertEqual(len(transport.calls), 2)

    def test_503_with_a_header_waits_its_value_floored_at_the_base(self) -> None:
        for header, wait in (("90", 90.0), ("1", 2.0), ("nan", 2.0)):
            with self.subTest(header=header):
                transport = FakeTransport(status(503, {"Retry-After": header}), ok(search_body(as_of=None)))
                sleep = FakeSleep()
                make_client(transport, sleep, POLICY).search("example query")
                self.assertEqual(sleep.calls, [wait])

    def test_two_503s_are_a_server_error_after_two_requests(self) -> None:
        transport = FakeTransport(status(503), status(503))
        sleep = FakeSleep()
        with self.assertRaises(ServerError) as cm:
            make_client(transport, sleep, POLICY).search("example query")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(len(sleep.calls), 1)
        self.assertEqual(cm.exception.status, 503)

    def test_a_503_with_a_header_over_the_ceiling_raises_at_once(self) -> None:
        transport = FakeTransport(status(503, {"Retry-After": "301"}))
        sleep = FakeSleep()
        with self.assertRaises(RetryAfterTooLong):
            make_client(transport, sleep, POLICY).search("example query")
        self.assertEqual(sleep.calls, [])

    def test_no_http_response_is_never_retried(self) -> None:
        transport = FakeTransport(no_response("timeout"))
        sleep = FakeSleep()
        with self.assertRaises(TransportError) as cm:
            make_client(transport, sleep, POLICY).search("example query")
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(sleep.calls, [])
        self.assertEqual(cm.exception.reason, "timeout")


class SeamTests(unittest.TestCase):
    def test_the_limiter_slot_is_not_held_while_sleeping(self) -> None:
        limiter = RecorderLimiter()
        sleep = FakeSleep(limiter)
        transport = FakeTransport(status(429, {"Retry-After": "5"}), ok(search_body(as_of=None)))
        make_client(transport, sleep, POLICY, limiter=limiter).search("example query")
        self.assertEqual(sleep.calls, [5.0])
        self.assertEqual(limiter.events, ["enter:search", "exit:search", "enter:search", "exit:search"])

    def test_gate_before_raising_sends_nothing_and_skips_after(self) -> None:
        gate = RecorderGate(fail_before=RuntimeError("stop"))
        transport = FakeTransport(ok(search_body(as_of=None)))
        with self.assertRaises(RuntimeError):
            make_client(transport, gate=gate).search("example query")
        self.assertEqual(transport.calls, [])
        self.assertEqual(gate.records, [])

    def test_after_gets_one_record_per_attempt_including_exceptions(self) -> None:
        gate = RecorderGate()
        transport = FakeTransport(status(429, {"Retry-After": "5"}), RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            make_client(transport, FakeSleep(), POLICY, gate=gate).search("example query")
        self.assertEqual(gate.before_kinds, ["search", "search"])
        self.assertEqual([(r.attempt, r.http_status) for r in gate.records], [(1, 429), (2, None)])

    def test_the_guard_checks_every_attempt(self) -> None:
        seen: list[str] = []

        class Counting(DatedGuard):
            def check_request(self, method: str, path: str, body: Mapping[str, object] | None) -> None:
                seen.append(path)
                super().check_request(method, path, body)

        transport = FakeTransport(status(429, {"Retry-After": "5"}), ok(search_body()))
        make_client(transport, FakeSleep(), POLICY).search("example query", guard=Counting(CUTOFF))
        self.assertEqual(seen, ["/v1/search", "/v1/search"])


class ConstructionTests(unittest.TestCase):
    FIELDS = ("base_wait_s", "max_backoff_s", "max_retry_after_s", "max_total_wait_s")

    def test_non_finite_and_wrong_types_are_refused_for_each_field(self) -> None:
        for field_name in self.FIELDS:
            bads: list[Any] = [float("nan"), float("inf"), float("-inf"), True, 10**400, "5", None]
            for bad in bads:
                with self.subTest(field=field_name, bad=repr(bad)[:12]):
                    kwargs: dict[str, Any] = {field_name: bad}
                    with self.assertRaises(ValueError) as cm:
                        RetryPolicy(**kwargs)
                    self.assertNotIsInstance(cm.exception, OverflowError)

    def test_a_huge_int_is_a_value_error_not_an_overflow_error(self) -> None:
        with self.assertRaises(ValueError):
            RetryPolicy(base_wait_s=10**400)

    def test_ordering_violations_are_refused(self) -> None:
        for kwargs in (
            {"base_wait_s": 0.5},
            {"base_wait_s": 40.0},
            {"max_backoff_s": 500.0},
            {"max_retry_after_s": 20.0},
            {"max_total_wait_s": -1.0},
            {"max_retry_after_s": -1.0},
        ):
            with self.subTest(**kwargs):
                with self.assertRaises(ValueError):
                    RetryPolicy(**kwargs)

    def test_the_boundaries_and_defaults_are_accepted(self) -> None:
        RetryPolicy()
        RetryPolicy(base_wait_s=1, max_backoff_s=1, max_retry_after_s=1, max_total_wait_s=0)
        d = RetryPolicy()
        self.assertEqual((d.base_wait_s, d.max_backoff_s, d.max_retry_after_s, d.max_total_wait_s), (2.0, 30.0, 300.0, 600.0))

    def test_every_field_is_at_most_a_day(self) -> None:
        # RetryPolicy(1e100, ...) passed and time.sleep raised OverflowError on the first 429
        RetryPolicy(base_wait_s=86400, max_backoff_s=86400, max_retry_after_s=86400, max_total_wait_s=86400)
        fields = ("base_wait_s", "max_backoff_s", "max_retry_after_s", "max_total_wait_s")
        for field in fields:
            for bad in (86401, 86400.5, 1e100, 10**400):
                with self.subTest(field=field, bad=repr(bad)[:10]):
                    values: dict[str, Any] = dict.fromkeys(fields, 86400)
                    values[field] = bad
                    with self.assertRaises(ValueError) as cm:
                        RetryPolicy(**values)
                    self.assertIn(field, str(cm.exception))
        policy = RetryPolicy(base_wait_s=86400, max_backoff_s=86400, max_retry_after_s=86400, max_total_wait_s=86400)
        sleep = FakeSleep()
        make_client(FakeTransport(status(429), ok(search_body(as_of=None))), sleep, policy).search("q")
        self.assertEqual(sleep.calls, [86400.0])

    def test_client_timeout_is_checked(self) -> None:
        bads: list[Any] = [float("nan"), 0, -1, True, float("inf"), "9", 1e10, 10**400, 3600.5, 86400, 86401, 1e100]
        for bad in bads:
            with self.subTest(bad=repr(bad)[:12]):
                with self.assertRaises(ValueError):
                    Client("https://api.jevlin.ai", Secret(SENTINEL), timeout_s=bad)
        self.assertIsNotNone(Client("https://api.jevlin.ai", Secret(SENTINEL)).transport)
        Client("https://api.jevlin.ai", Secret(SENTINEL), timeout_s=3600)
        Client("https://api.jevlin.ai", Secret(SENTINEL), timeout_s=0.5)

    def test_sleep_refuses_a_value_outside_the_policy(self) -> None:
        client = make_client(FakeTransport(), FakeSleep(), POLICY)
        for bad in (float("nan"), float("inf"), -1.0, 0.0, 1.9, 300.5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    client._sleep(bad)


if __name__ == "__main__":
    unittest.main()
