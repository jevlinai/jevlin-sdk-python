"""Checked by `mypy --strict` in CI and never run (the name does not match test*.py).

With `warn_unused_ignores`, each ignore below is an error if the type it guards ever widens to Any.
"""
from jevlin import (
    Account,
    AsyncClient,
    Client,
    FastSets,
    FeedbackEvent,
    LimitsState,
    Trace,
    TracePage,
)


def use(client: Client) -> None:
    page: TracePage = client.traces.list(limit=10)
    trace: Trace = client.traces.get(page.traces[0].trace_id)
    account: Account = client.account()
    limits: LimitsState = client.limits.set(daily_micros=0)
    sets: FastSets = client.fast_sets()
    client.feedback(trace.trace_id, [FeedbackEvent("result.cited", url="https://example.com/a")])
    client.feedback(trace.trace_id, [{"type": "judge.agree"}])
    x: int = page.traces[0].trace_id  # type: ignore[assignment]
    y: int = sets.sets[0].providers  # type: ignore[assignment]
    FeedbackEvent("result.liked")  # type: ignore[arg-type]
    print(account.tiers_allowed, limits.today, x, y)


async def use_async(client: AsyncClient) -> None:
    page: TracePage = await client.traces.list()
    trace: Trace = await client.traces.get("trace-id")
    account: Account = await client.account()
    limits: LimitsState = await client.limits.get()
    sets: FastSets = await client.fast_sets()
    await client.feedback(trace.trace_id, [{"type": "judge.agree"}])
    x: int = limits.tenant_id  # type: ignore[assignment]
    print(page.next_before, account.default_tier, sets.default, x)
