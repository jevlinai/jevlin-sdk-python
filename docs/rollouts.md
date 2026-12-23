# Rollouts

`client.rollouts`, and `rollout_handle` on a search or a page read, need jevlin 0.3.0 or later.

A rollout is one attempt at one question. Tag your searches and page reads with `rollout=` ([Search](search.md)),
then attach the answer, the outcome and a reward afterwards, and read the whole record back. These calls spend
nothing and take no limiter slot or gate. They need a key with the `search` scope (writes) or `read` scope (summary
and export).

Writing an outcome, the summary, the export and creating a managed rollout need a project that keeps search content
(`403 rollouts_require_retention` otherwise). `delete_outcomes` and `delete_managed` do not: what was stored can
always be deleted.

## Outcomes

```python
from jevlin import Client

client = Client()
stored = client.rollouts.put_outcome(
    question_id="q-1",
    rollout_id="attempt-1",
    group_id="run-7",
    answer={"choice": "b"},
    outcome={"choice": "a"},
    reward=0.0,
    resolved_at="2026-03-01T00:00:00Z",
)
print(stored.stored, stored.expires_at)
```

A write is an upsert keyed by `(question_id, rollout_id)`: a later write replaces the earlier one whole, so state
every field. `answer` and `outcome` are required (any JSON, `None` included, each at most 16 KiB as compact JSON in UTF-8);
`reward` and `resolved_at` are optional. The ids are 1 to 128 of `[A-Za-z0-9._:-]`. Outcomes are kept as long as
the project's traces (30 days at most), counted from the last write.

`delete_outcomes` removes your own outcomes, named one way: `question_id` with `rollout_id`, `question_id` alone, or
`group_id` alone. It returns `OutcomesDeleted.deleted`, the number removed by the last attempt: if the client retried, an earlier attempt may
have removed more. Any other combination is a `ValueError`.

```python
removed = client.rollouts.delete_outcomes(question_id="q-1", rollout_id="attempt-1")
```

## Summary

```python
page = client.rollouts.summary(question_id="q-1", limit=100)
for row in page.rollouts:
    print(row["rollout_id"], row["searches"], row["reward"])
print(page.totals["cost_micros"], page.next_cursor)
```

`summary` returns the counts of searches and page reads (dated and live, cache hits, cost) per rollout, per question,
per group and in total. The rows are the service's objects as sent. `limit` is 1 to 1000. Pass `next_cursor` as
`cursor` for the next page (it is empty on the last). `since` and `until` are aware datetimes or RFC 3339 strings in
whole seconds.

`run_key="<run key id>"` selects the rollouts of that run key's group and adds `run`, the key's use of the usage
ledger. It cannot go with `group_id` or `view="managed"`. A `key` field inside `run["key"]`, where the key's secret would be, is
dropped.

## Export

```python
page = client.rollouts.export(question_id="q-1", limit=20)
for line in page.lines:
    print(line["rollout_id"], line["reward"], len(line["steps"]))
more = page.next_cursor
```

An export's `limit` is 1 to 100 (the service's default is 20). `export` returns one page of the NDJSON export: `lines` are the `kind: "rollout"` lines as sent, `end` is the closing
line (its `error`, if present, means a failure cut the page short: resume from `next_cursor`), and `other_lines`
holds any line of a kind this package does not know. Read `kind` on every line and on every step, and skip what you
do not know. On a page whose end line has an `error`, the line the failure cut is left out.

A page with no end line was cut short, and a page that failed before its first whole rollout holds nothing. Neither is
the last page: `export` raises `UnexpectedResponse`. Ask again from the same cursor, with a smaller `limit`.

The page is read whole into memory. One rollout's line can hold 64 MiB and a page can come near 96 MiB; the
transport reads at most 128 MiB of an export (`UnexpectedResponse` past it), and the whole page must arrive within
`timeout_s`. In memory a page takes several times its size. So keep `limit` small for read-heavy rollouts, export one
with `rollout_id`, or give the client a longer `timeout_s`. The service itself stops reading a page after about two
minutes, so a `timeout_s` much past that gains nothing.

**No date guard covers an export.** Like a trace, its documents are returned as stored, a live search's included, so
do not hand them to a policy that must not see past a cutoff. They are third-party search results and remain subject
to their providers' terms.

## Managed rollouts

A managed rollout is pinned to one cutoff and held to a budget of at most 5 searches and 3 page reads. The hosted
service offers them (`403 managed_rollouts_disabled` where they are off).

```python
rollout = client.rollouts.create_managed(
    question_id="q-1",
    rollout_id="attempt-1",
    arm="dated",
    as_of="2026-01-01T00:00:00Z",
    max_searches=3,
    max_reads=2,
)
assert rollout.search_provider is not None  # the answer always names the provider the rollout is bound to
result = client.search(
    "an invented query",
    as_of=rollout.as_of,
    providers=[rollout.search_provider],
    tier="balanced",
    max_results=10,
    rollout={"question_id": rollout.question_id, "rollout_id": rollout.rollout_id},
    rollout_handle=rollout.rollout_handle,
    tool_id="s1",
)
page = client.fetch(
    ["https://example.com/a"],
    as_of=rollout.as_of,
    max_chars=6000,
    rollout_handle=rollout.rollout_handle,
    tool_id="r1",
)
client.rollouts.put_outcome(
    question_id="q-1",
    rollout_id="attempt-1",
    answer="a",
    outcome="a",
    rollout_handle=rollout.rollout_handle,
)
```

`rollout_handle` is sent as `Jevlin-Rollout` and `tool_id` (your own id for the operation, retried with the same body)
as `Jevlin-Tool-Id`. A search and a read take both or neither: one without the other is a `ValueError`.

The service takes only this body from a managed rollout, and answers `400 invalid_request` to anything else:

- a search: `query`, `as_of` (the rollout's), `providers` (the rollout's `search_provider`, alone), `tier="balanced"`,
  `max_results=10` and `rollout` (its `question_id` and `rollout_id`);
- a read: one URL, the rollout's `as_of`, `max_chars=6000` and, if you like, `rollout`.

An outcome write that carries the handle closes the rollout; it and `delete_managed` need no `tool_id`.
`create_managed` returns `ManagedRollout`. `created` is False on an exact retry of a retained create, which a retry
inside the client can be after a 5xx answer to its first attempt. An answer with no `rollout_handle` is an `UnexpectedResponse`.
`delete_managed(handle)` removes it. `summary` and `export` list managed rollouts with `view="managed"`, and
`rollout_handle` selects one generation.

`search_provider` (`"keenable"` or `"perplexity-search"`) on `create_managed` binds the rollout's dated searches to one
provider. Leave it out and the deployment's default applies (it is not sent); `ManagedRollout.search_provider` says which
one the rollout is bound to. A provider the deployment does not offer is `400 rollout_search_provider_not_offered`, and
one whose terms do not allow training for the account is `403 rollout_search_provider_terms`.

## Async

`AsyncClient.rollouts` has the same calls as coroutines, with the same parameters, in the client's pool.
