# Run keys and `jevlin.rl`

## Where run keys are available

Run keys are live on `api.jevlin.ai`. To create one you need a key with the `keys:mint` scope, which a project's owner or admin issues on the platform's API keys page. A deployment without run keys answers `404 unknown_route` (a `RequestRefused`). The run-key tests in this repository run offline, against answers written from the service's documented behaviour.

## A run key for each run

A pinned run key is an `sr-` key that a key with the `keys:mint` scope mints for one run or rollout group: every call it makes is a dated search or page read at one cutoff, within its budgets, until it expires. The trainer keeps the minting key; the rollout's tool layer gets the run key.

```python
import datetime as dt
from jevlin import Client, KeyBudget, KeySource

trainer = Client()  # the key in JEVLIN_API_KEY, which needs keys:mint
cutoff = dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)  # the cutoff you chose for this run
minted = trainer.run_keys.mint(
    as_of=cutoff,
    expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=6),
    budget=KeyBudget(searches=200, reads=100, spend_micros=2_000_000),
    group_id="step-412",
    label="run 7",
    secret_file="run-7.key",
)
print(minted.info.id, minted.info.expires_at)  # the id and the expiry: never the key

worker = Client(key=KeySource.from_file("run-7.key"), pinned_as_of=cutoff)
result = worker.search("example query")  # no as_of: the key's cutoff, checked on every answer
```

- **Where the secret goes.** The service shows a run key's secret once, in the mint's answer. `mint` needs exactly one destination: `secret_file=PATH` or `return_secret=True` (neither, or both, is a `ValueError` before anything is sent). With `secret_file`, the file is created empty with mode 0600 before the request is sent, and refused (`ConfigError`, nothing sent) if the path exists, is a link or a directory, or its directory is missing; on POSIX its directory must be owned by you and not writable by group or other (else a `ValueError`, nothing sent; it is the directory the OS resolves for the path, opened once, and the file is created and synced through that same descriptor), and is fsynced before sending, so the file's name survives a crash (a failure there is a `ConfigError`, nothing sent); on the 201 the key and a newline are written, so `KeySource.from_file` reads it back. After any other answer the file is removed. If the write fails, the client revokes the key with one `DELETE` and raises `RunKeyWriteError` (`.revoked` says whether that worked). The same happens if the path no longer names the file it created when the key is written (removed or replaced while the mint was in flight, checked before the write and after the fsync); that path is then left alone. So does a file that stopped being yours and private (owner, mode 0600) before the key was written or before it was synced (anything written is wiped first). Keep the directory private to the trainer: a process that can change it could still unlink the file just as it is closed, which no check can see. With `return_secret=True`, `minted.secret` is a `Secret`: redacted in `repr`, `str` and `format`, and it cannot be pickled.
- **Pin the worker to your cutoff.** Build the worker's client with `pinned_as_of=` the `as_of` you passed to `mint`, not `minted.info.as_of`: the pin is what every answer is checked against, so it must come from your run's choice, never from an answer. `mint` also checks the 201 itself: if it describes another `as_of`, `expires_at`, a budget field you set, other `scopes` or another `group_id`, nothing is written, the key is revoked with one `DELETE`, and `RunKeyMismatch` is raised (`.field` names the field, `.revoked` says whether the revoke worked).
- **Never print the key.** No result, `RunKeyInfo`, exception or log record of this package holds it, and `list()` drops a `key` field if one appears. Keep it out of argv, logs and shared files yourself.
- **An interrupted mint** (the process dies while the request is in flight) leaves the empty 0600 file behind. A key may have been minted: check `trainer.run_keys.list()`. A new mint refuses that path until you remove the file. An interrupt (`KeyboardInterrupt`, or any other exception) once the 201 has arrived is different: the client removes the file and, if the 201's id has already passed its checks, sends one `DELETE` for the key. Then it lets the exception propagate with `jevlin_run_key_revoked` set on it: True; False (not confirmed, or no `DELETE` could be sent: the key may be live, check `trainer.run_keys.list()`); or None if the `DELETE` itself failed. A mint sends at most one `DELETE`, and the exception that propagates is always the first one: if the cleanup itself fails (a second interrupt, say), that failure's type name is in `jevlin_cleanup_error`.
- **Retries.** A mint is retried only after `429 rate_limited` (nothing was minted), under the client's `RetryPolicy`. Every 5xx and every missing response raises at once: `502 reload_failed` and `503 paused` say no key was minted; `500 run_key_not_revoked` raises `RunKeyNotRevoked`, whose `.message` names the key's id (redacted, never part of its `str`): revoke that id, then mint again; anything else (also a 2xx other than 201, and a 5xx whose body was too large to read) says a key may have been minted: check `list()`. `list()` and `revoke()` are safe to repeat and retry like any call.
- **Using the key.** `Client(..., pinned_as_of=cutoff)` sends a search or read with no `as_of` (the service applies the key's) and checks every answer: the echoed cutoff must be the pinned one, and a search sent without `as_of` must say `filters_applied.as_of.source == "key"`. A read has no `filters_applied`; its top-level `as_of` echo is checked. `RolloutTag.for_run_key(minted.info, question_id, rollout_id)` (in `jevlin.rl`) builds a tag that carries the key's `group_id`.

## Limits for a run: `jevlin.rl`

`jevlin.rl` holds three helpers for training and evaluation runs: `AccountLimiter`, `RunBudget` and `RolloutTag`. The core client never imports them.

- **`AccountLimiter` is opt-in, and it serializes calls.** A `Client` uses it only when given `limiter=AccountLimiter()`. It allows one call in flight per bucket (search, read) per process, and starts a call only `min_interval_s` (1 to 3600 s, 1 by default) after the previous one in that bucket ended. An RL framework that runs many rollouts at once will queue them behind it, so pass it only if you want that.
- **The limiter and the caps are per process.** Neither sees another process of the same account. The service's own fair share, and its `Retry-After`, which the client honours, still decide: the limiter is courtesy spacing on top, not a replacement.
- **`RunBudget`** (`Client(gate=RunBudget(...))`) caps calls (`max_searches`, `max_reads`) and spend (`max_spend_micros`, against the `worst_case_micros` you give it for the next call). It reserves each call before it is sent, so threads cannot share out the last slot twice. Its count rule is the client's: a cache hit or a 4xx is not counted, while a 5xx or a call with no response is. Spend adds each attempt's reported `cost_micros`; a counted attempt that reports no cost (no response, a 5xx) adds its `worst_case_micros` instead, since it may have been charged. With `max_spend_micros`, `worst_case_micros` must give a positive bound for search and read (a kind capped at 0 calls may be left out), or construction raises `ValueError`. `RunBudget` is a client-side guard that is only as good as those bounds: a charge above its bound is still added, shown in `snapshot().overrun_micros`, and once spend reaches the cap no further call is sent. The hard cap is the service-side budget on the pinned run key (a call past it is `402 run_budget_exhausted`); it also counts a cache hit as a search, so the two counts can differ.

```python
from jevlin import Client
from jevlin.rl import AccountLimiter, RolloutTag, RunBudget

budget = RunBudget(max_searches=200, max_reads=100)  # with max_spend_micros, also give worst_case_micros
client = Client(limiter=AccountLimiter(), gate=budget)
tag = RolloutTag("q-17", "r-3", group_id="step-412")
result = client.search("example query", as_of="2026-03-01T00:00:00Z", rollout=tag.to_wire())
print(budget.snapshot())
```

`RolloutTag(question_id, rollout_id, group_id=None)` is the `rollout` a search or read carries (`to_wire()` gives the mapping); each id is 1 to 128 characters of `[A-Za-z0-9._:-]`, else a `ValueError`.
