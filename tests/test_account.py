"""Account, spend limits and fast presets: paths, bodies, statuses and answers, checked against the API's OpenAPI
contract (`AccountResponse`, `LimitsResponse`, `FastSetsResponse`)."""
import asyncio
import unittest
from typing import Any

from jevlin import (
    AsyncClient,
    AuthError,
    FastSets,
    HttpResponse,
    RateLimited,
    RequestRefused,
    Secret,
    ServerError,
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
    ok,
    status,
)

ACCOUNT = {
    "tenant_id": "t-1",
    "key": {"id": "k1", "label": "ci", "scopes": ["read"], "expires_at": "2026-10-18T09:00:00Z"},
    "rate": {"per_minute": 10, "burst": 10, "per_hour": 60, "concurrent": 2},
    "spend": {"daily_ceiling_micros": 5000000, "spent_today_micros": 1, "credits_exhausted": False},
    "caps": {"daily_micros": 5000000, "weekly_micros": 0, "monthly_micros": 0},
    "retention": {"content": True, "training_consent": False},
    "tiers_allowed": ["fast", "balanced"],
    "default_tier": "balanced",
    "console_url": "https://example.com/console",
    "later_field": 1,
}
LIMITS = {
    "tenant_id": "t-1",
    "limits": {"daily_micros": 0, "weekly_micros": 0, "monthly_micros": 9},
    "today": {"spent_micros": 1, "ceiling_micros": 9, "remaining_micros": 8},
    "week": {"spent_micros": 1, "cap_micros": 0},
    "month": {"spent_micros": 1, "cap_micros": 9, "remaining_micros": 8},
    "later_field": 2,
}
FAST_SETS = {
    "default": "economy",
    "sets": [{"name": "economy", "providers": ["exa", "brave"], "estimated_cost_micros": 1300, "later_field": 4}],
    "later_field": 3,
}


def call_route(client: Any, name: str) -> Any:
    if name == "account":
        return client.account()
    if name == "limits.get":
        return client.limits.get()
    if name == "limits.set":
        return client.limits.set(daily_micros=1)
    return client.fast_sets()


ANSWERS = {"account": ACCOUNT, "limits.get": LIMITS, "limits.set": LIMITS, "fast_sets": FAST_SETS}


class AccountTests(unittest.TestCase):
    def test_account_is_a_get_and_its_answer_is_typed(self) -> None:
        t = FakeTransport(ok(ACCOUNT))
        got = make_client(t).account()
        call = t.calls[0]
        self.assertEqual((call.method, call.url, call.body), ("GET", BASE_URL + "/v1/account", None))
        self.assertEqual((got.tenant_id, got.default_tier, got.console_url), ("t-1", "balanced", "https://example.com/console"))
        self.assertEqual((got.key, got.rate, got.spend), (ACCOUNT["key"], ACCOUNT["rate"], ACCOUNT["spend"]))
        self.assertEqual((got.caps, got.retention), (ACCOUNT["caps"], ACCOUNT["retention"]))
        self.assertEqual((got.tiers_allowed, got.raw["later_field"]), (("fast", "balanced"), 1))

    def test_limits_get_is_a_get_and_its_answer_is_typed(self) -> None:
        t = FakeTransport(ok(LIMITS))
        got = make_client(t).limits.get()
        call = t.calls[0]
        self.assertEqual((call.method, call.url, call.body), ("GET", BASE_URL + "/v1/limits", None))
        self.assertEqual((got.tenant_id, got.limits, got.today), ("t-1", LIMITS["limits"], LIMITS["today"]))
        self.assertEqual((got.week, got.month, got.raw["later_field"]), (LIMITS["week"], LIMITS["month"], 2))

    def test_fast_sets_is_a_get_and_its_answer_is_typed(self) -> None:
        t = FakeTransport(ok(FAST_SETS))
        got = make_client(t).fast_sets()
        call = t.calls[0]
        self.assertEqual((call.method, call.url, call.body), ("GET", BASE_URL + "/v1/fast-sets", None))
        one = got.sets[0]
        self.assertEqual((got.default, one.name, one.estimated_cost_micros), ("economy", "economy", 1300))
        self.assertEqual(one.providers, ("exa", "brave"))
        self.assertEqual((got.raw["later_field"], one.raw["later_field"]), (3, 4))

    def test_absent_fields_are_tolerated(self) -> None:
        client = make_client(FakeTransport(ok({}), ok({}), ok({})))
        a = client.account()
        self.assertEqual((a.tenant_id, a.key, a.spend, a.tiers_allowed, a.console_url), ("", {}, {}, (), ""))
        limits = client.limits.get()
        self.assertEqual((limits.limits, limits.week), ({}, {}))
        sets: FastSets = client.fast_sets()
        self.assertEqual((sets.default, sets.sets), ("", ()))


class SetLimitsTests(unittest.TestCase):
    def test_only_the_windows_named_are_sent(self) -> None:
        t = FakeTransport(ok(LIMITS), ok(LIMITS), ok(LIMITS))
        limits = make_client(t).limits
        got = limits.set(daily_micros=5)
        limits.set(daily_micros=0)
        limits.set(weekly_micros=2, monthly_micros=3)
        self.assertEqual((t.calls[0].method, t.calls[0].url), ("POST", BASE_URL + "/v1/limits"))
        self.assertEqual(
            [c.json() for c in t.calls], [{"daily_micros": 5}, {"daily_micros": 0}, {"weekly_micros": 2, "monthly_micros": 3}]
        )
        self.assertEqual(got.limits, LIMITS["limits"])

    def test_bad_caps_send_nothing(self) -> None:
        t = FakeTransport()
        limits = make_client(t).limits
        kw: dict[str, Any]
        for kw in ({}, {"daily_micros": -1}, {"weekly_micros": True}, {"monthly_micros": 1.5}, {"daily_micros": "1"}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                limits.set(**kw)
        self.assertEqual(t.calls, [])

    def test_a_failed_reload_is_retried_once(self) -> None:
        t = FakeTransport(status(502, None, "reload_failed"), ok(LIMITS))
        make_client(t).limits.set(daily_micros=1)
        self.assertEqual(len(t.calls), 2)


class ErrorTests(unittest.TestCase):
    def test_each_documented_error_is_its_exception(self) -> None:
        cases: tuple[tuple[str, int, str, type[Exception]], ...] = (
            ("account", 401, "bad_key", AuthError),
            ("account", 429, "rate_limited", RateLimited),
            ("account", 503, "overloaded", ServerError),
            ("limits.get", 401, "bad_key", AuthError),
            ("limits.get", 403, "scope", AuthError),
            ("limits.set", 400, "invalid_request", RequestRefused),
            ("limits.set", 401, "bad_key", AuthError),
            ("limits.set", 403, "pinned_key_dated_only", AuthError),
            ("limits.set", 408, "body_timeout", RequestRefused),
            ("limits.set", 502, "reload_failed", ServerError),
            ("fast_sets", 401, "bad_key", AuthError),
            ("fast_sets", 429, "concurrency", RateLimited),
            ("fast_sets", 503, "overloaded", ServerError),
        )
        for name, code, err, expected in cases:
            # twice: a 5xx is retried once
            t = FakeTransport(*[status(code, {"Retry-After": "9999" if code == 429 else "2"}, err)] * 2)
            with self.subTest(call=name, code=code), self.assertRaises(expected) as cm:
                call_route(make_client(t), name)
            self.assertEqual((getattr(cm.exception, "status", None), getattr(cm.exception, "code", None)), (code, err))


class SeamTests(unittest.TestCase):
    def test_no_slot_and_no_gate(self) -> None:
        limiter = RecorderLimiter()
        t = FakeTransport(*[ok(ANSWERS[n]) for n in ANSWERS])
        client = make_client(t, gate=RunBudget(max_searches=0, max_reads=0), limiter=limiter)
        for name in ANSWERS:
            call_route(client, name)
        self.assertEqual((limiter.events, len(t.calls)), ([], 4))

    def test_the_seam_refuses_what_these_routes_do_not_take(self) -> None:
        t = FakeTransport()
        client = make_client(t)
        routes = (("GET", "/v1/account"), ("GET", "/v1/limits"), ("POST", "/v1/limits"), ("GET", "/v1/fast-sets"))
        kw: dict[str, Any]
        for method, path in routes:
            for kw in ({"kind": "read"}, {"guard": DatedGuard(CUTOFF)}, {"query": {"a": "b"}}, {"success": 202}):
                with self.subTest(method=method, path=path, kw=list(kw)), self.assertRaises(ValueError):
                    client._send(method, path, None, **kw)
        for method, path in (("POST", "/v1/account"), ("DELETE", "/v1/limits"), ("POST", "/v1/fast-sets")):
            with self.subTest(method=method, path=path), self.assertRaises(ValueError):
                client._send(method, path, None)
        for path in ("/v1/account", "/v1/limits", "/v1/fast-sets"):
            with self.subTest(body_on=path), self.assertRaises(ValueError):
                client._send("GET", path, {"a": 1})
        self.assertEqual(t.calls, [])


class KeyTests(unittest.TestCase):
    def assert_clean(self, *texts: str) -> None:
        for text in texts:
            self.assertFalse(has_part(text), text)

    def test_an_echoed_key_never_reaches_a_result(self) -> None:
        for name, answer in ANSWERS.items():
            echoed = {**answer, "later_field": SENTINEL, SENTINEL: SENTINEL, "request_id": SENTINEL}
            if "tenant_id" in answer:
                echoed["tenant_id"] = SENTINEL
            if name == "account":
                echoed["key"] = {"id": "k1", "label": SENTINEL, "secret": SENTINEL}
            if name == "fast_sets":
                echoed["sets"] = [{"name": SENTINEL, "providers": [SENTINEL]}]
            client = make_client(FakeTransport(ok(echoed, {"x-request-id": SENTINEL})))
            with self.subTest(call=name):
                got = call_route(client, name)
                self.assert_clean(repr(got), repr(got.raw), repr(client.limits))

    def test_an_echoed_key_never_reaches_an_error(self) -> None:
        for name in ANSWERS:
            body = ('{"error":"%s","code":"%s","request_id":"%s"}' % (SENTINEL, SENTINEL, SENTINEL)).encode()
            t = FakeTransport(HttpResponse(status=403, body=body, headers={"x-request-id": SENTINEL}))
            with self.subTest(call=name), LogCapture().active() as logs, self.assertRaises(AuthError) as cm:
                call_route(make_client(t), name)
            self.assert_clean(str(cm.exception), repr(cm.exception), repr(vars(cm.exception)), logs.text())


class AsyncTests(unittest.TestCase):
    def test_the_async_calls_match_the_sync_ones(self) -> None:
        async def run() -> None:
            t = FakeTransport(ok(ACCOUNT), ok(LIMITS), ok(LIMITS), ok(FAST_SETS))
            async with AsyncClient(BASE_URL, Secret(SENTINEL), transport=t, sleep=FakeSleep()) as c:
                account = await c.account()
                before = await c.limits.get()
                after = await c.limits.set(daily_micros=0, weekly_micros=1, monthly_micros=2)
                sets = await c.fast_sets()
                self.assertFalse(has_part(repr(c.limits)))
            self.assertEqual((account.tenant_id, before.tenant_id, after.month), ("t-1", "t-1", LIMITS["month"]))
            self.assertEqual(sets.default, "economy")
            self.assertEqual(
                [(x.method, x.url.removeprefix(BASE_URL)) for x in t.calls],
                [("GET", "/v1/account"), ("GET", "/v1/limits"), ("POST", "/v1/limits"), ("GET", "/v1/fast-sets")],
            )
            self.assertEqual(t.calls[2].json(), {"daily_micros": 0, "weekly_micros": 1, "monthly_micros": 2})

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
