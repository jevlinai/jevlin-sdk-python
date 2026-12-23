# Account, limits, traces and feedback

The calls in this guide need jevlin 0.3.0 or later.

These calls read your account and your stored requests, set your own spend caps and label results. They spend
nothing and take no limiter slot or gate. Each needs a key with the scope named below (a key with no scopes may make
all of them). A [run key](run-keys.md) may read the account, the limits and the fast presets; the service refuses it
traces, feedback and setting limits (`403 pinned_key_dated_only`).

## Account

```python
from jevlin import Client

client = Client()
account = client.account()
print(account.key["id"], account.default_tier, account.tiers_allowed)
print(account.spend["remaining_today_micros"], account.console_url)
```

`account()` (scope `read`) describes the key that made the call and its account. `key`, `rate`, `spend`, `caps` and
`retention` are the service's objects as sent; `key` never holds the secret. The credit balance is not there:
`console_url` is where it is.

## Spend limits

```python
state = client.limits.get()
print(state.limits["daily_micros"], state.today["remaining_micros"], state.week["spent_micros"])
state = client.limits.set(daily_micros=5_000_000)
```

The caps are your project's own, in micro-dollars, on calendar windows in UTC. `get` needs the scope `read` and `set`
the scope `limits`. `set` sends only the windows you name: a window left out stays as it is, and `0` clears that
window's cap. It needs at least one window. A new cap takes effect within seconds, not at once. A `ServerError` with
the code `reload_failed` (502) means the caps were saved and are not yet in force.

## Fast presets

```python
presets = client.fast_sets()
for preset in presets.sets:
    print(preset.name, preset.providers, preset.estimated_cost_micros)
print(presets.default)
```

`fast_sets()` (scope `read` or `search`) lists the presets a `fast` search may run. `estimated_cost_micros` is an
estimate for one search, not a charge.

## Traces

A trace is one of your requests as the service stored it. A search's `request_id` is its trace id.

```python
page = client.traces.list(limit=20, since="2026-03-01T00:00:00Z")
for row in page.traces:
    print(row.trace_id, row.at, row.tier, row.cost_micros, row.query)
if page.next_before:
    older = client.traces.list(limit=20, before=page.next_before)
```

```python
trace = client.traces.get(page.traces[0].trace_id)
print(trace.expires_at, trace.response["query"])
```

`list` and `get` need the scope `read`. `list` returns summaries, newest first: `limit` is 1 to 200, `before` is the
`next_before` of the page before (empty on the last) or an instant, and `since` and `until` are aware datetimes or
RFC 3339 strings in whole seconds. An account that keeps no content has no `query` on its rows. Traces are kept for a
limited time, which `page.window` states. `get` returns the stored `summary` and `response` as sent, and
`live_thinking` while an arm is still out. A `trace_id` is 1 to 128 of `[A-Za-z0-9_-]`.

**No date guard covers traces.** A trace holds the answer as it was returned, a live search's included, even on a
client with `pinned_as_of`. Do not hand one to a policy that must not see past a cutoff.

## Feedback

```python
from jevlin import FeedbackEvent

client.feedback(
    trace.trace_id,
    [
        FeedbackEvent("result.cited", url="https://example.com/a"),
        FeedbackEvent("answer.accepted"),
    ],
)
```

`feedback` (scope `search`) labels one of your own traces with 1 to 64 events, each a `FeedbackEvent` or a mapping of
`type`, `url` and `provider`. The types are `result.fetched`, `result.cited`, `result.rejected`,
`query.reformulated`, `session.abandoned`, `answer.accepted`, `judge.agree` and `judge.disagree`; the service, not
the client, refuses any other. The `result.*` types need a `url`.

Only a `429` is retried. A `5xx` raises `ServerError` at once, and a lost connection or a timeout raises
`TransportError`: the labels may then be recorded or not, and sending them again can record them twice.

## Async

`AsyncClient` has the same calls as coroutines, in its pool: `await client.account()`, `await client.limits.get()`,
`await client.traces.list()` and the rest.
