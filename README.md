# jevlin

A Python client for the Jevlin API: search, page reads, and dated search with a cutoff guard. `Client` is synchronous; `AsyncClient` runs the same calls as coroutines on worker threads. It uses the Python standard library only (Python 3.11 or later). No `curl` or any other binary is needed. `jevlin.tools` gives an agent or RL framework a `search` and a `read` tool, dated, with no adapter code.

## Quickstart

```
pip install jevlin
```

```python
from jevlin import Client
print(Client().search("example query").candidates)
```

Set `JEVLIN_API_KEY` to a key from https://platform.jevlin.ai. Documentation is at https://docs.jevlin.ai and the API reference at https://docs.jevlin.ai/api.

Short examples for agent and RL frameworks (OpenAI tool calls, MCP, TRL, veRL) are in [`examples/`](examples/README.md); they are not installed with the package.

On macOS, the python.org installers ship Python without trust roots, and the client uses the system's trust roots as Python sees them. Run the "Install Certificates" step once (`Install Certificates.command` in that Python's folder under Applications), or set `SSL_CERT_FILE` to a CA bundle. Without either, every call fails certificate verification (`CERTIFICATE_VERIFY_FAILED`, raised as a `TransportError`).

## A dated search

```python
import datetime as dt
from jevlin import Client

client = Client()
result = client.search(
    "example query",
    as_of=dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc),
    undated="drop",
)
for candidate in result.candidates:
    for citation in candidate.citations:
        print(citation.url, citation.published, citation.date_evidence)
```

Every call with an `as_of` is checked by a `DatedGuard`: the request is refused before it is sent unless it is at the cutoff and holds only fields this package builds, and a response is refused (`SnapshotGuardError`) if it was served at another cutoff or holds a result published after the cutoff's UTC day. A `published` is compared by its UTC day, read the same way on every supported Python version. A bare date is that day; it may be written `YYYY-MM-DD`, `YYYYMMDD`, `YYYY/MM/DD`, as an ISO week date (`YYYY-Www-D` or `YYYYWwwD`), as an ISO week alone (`YYYY-Www` or `YYYYWww`, which counts as the week's last day) or as an ordinal date (`YYYY-DDD`). A timestamp in the package's one timestamp format (`YYYY-MM-DD`, then `T`, `t` or a space, then a time and an optional zone) is the UTC day of its instant, read as UTC when it has no zone (so `2026-03-05T10:00:00` is refused under a 1 March cutoff). Any other text that starts with a date in one of those forms counts as that day when the rest is a time on that day at UTC or east of it, and as the next day otherwise. A week followed by a digit for its day (`YYYY-Www-D`, `YYYYWwwD`) is always read as that week date, never as the week alone followed by other text. Text that does not start with a date is not compared by day. The tool layer's page filter goes further: a timed value it cannot read is left out on every day (see "The cutoff instant" under tools). Pass your own `DatedGuard(as_of, allowed_providers=..., read_providers=...)` as `guard=` to also limit which providers may answer. `as_of` is an aware `datetime` or an RFC 3339 string with `Z` or an offset, in whole seconds; a naive datetime or a fractional second is a `ValueError`.

`client.fetch(["https://example.com/a"], as_of=...)` reads one to five pages, each named by a URL or by a `source_id` from a merged view. A dated read is refused like a search: served at another cutoff, or with a page whose `published` is after the cutoff's UTC day (by the same rules).

### Evidence, `use` and saved copies

A read page carries what the service knows about the copy it returned, and each field is `None` when the service did not send it: `saved_at` (when the copy was saved), `saved_basis` and `saved_precision` (how that time was found, and how exact it is), `copy_ref`, `published`, `date_evidence`, `attribution` (a read-only, hashable mapping with the licence and links to keep when you reuse the text) and, on a page that failed, `tried`, a tuple of `(provider, outcome)`. A search citation has `saved_at`. `provider`, `reason`, `saved_basis`, `saved_precision` and the outcomes in `tried` are open sets: a value this package has not seen is passed through as sent, never an error.

`use=` on `search` and `fetch` says what an answer is for: `"training"`, `"evaluation"` or `"serving"`. It needs a dated call (`as_of`, a guard or `pinned_as_of`), is sent only when you give it, and any other value is a `ValueError` before anything is sent. A service that does not accept the field yet refuses it, so leave it out against one. When you send it, the answer must say it was served for the same use (`result.use`); an answer that says another use, or none, is refused with a `SnapshotGuardError`.

A dated answer is also refused when a copy was saved after the cutoff. `saved_at` is compared as an instant; a copy saved to the day (`saved_precision` of `"day"`) counts only when the end of its own calendar day, in the offset it was written in, is at or before the cutoff, so a copy saved on the cutoff's own day is refused; any other known precision (second, hour or none) is compared as an instant. `saved_precision` is read without regard to ASCII case, and a precision this package does not know is treated as a day. A `saved_at` that cannot be read is refused, and so is a missing one when the copy's basis (`capture`, `revision`, `filing` or `version`) says it has one.

Which providers may answer stays your choice: pass `DatedGuard(as_of, allowed_providers=..., read_providers=...)` and list the names you accept. Without the sets, a provider this package has not seen is accepted.

To train or evaluate an agent on dated questions, see [`environments/jevlin_dated_search`](environments/jevlin_dated_search/README.md): 46 questions, each answered with search and reads limited to its own date. It is a separate project and is not part of the `jevlin` package.

## Keys

The supported ways to get a key are `KeySource.from_file`, `KeySource.from_env` and the default of `Client()` (the `JEVLIN_API_KEY` variable). `Client` takes a `Secret`, never a plain `str`: a string key is a `ValueError`. `Client()` with no key reads `JEVLIN_API_KEY` once, when it is built, and its base URL defaults to `https://api.jevlin.ai` (`jevlin.DEFAULT_BASE_URL`); a missing or unusable variable is a `ConfigError`. Another https host needs `allow_custom_base_url=True`.

- `KeySource.from_file(path)`: the file must be a regular file (a symlink is refused), hold the key alone on one line, be at most 4096 bytes plus one trailing `\n` or `\r\n` (as `run_keys.mint` writes it), and be mode 0600 (no group or other bits). It is read as UTF-8, and one leading byte-order mark (as Windows editors write) is dropped. The mode check is skipped on Windows, where mode bits mean nothing: keep the file in a directory only you can read.
- `KeySource.from_env("JEVLIN_API_KEY")`: the name must be a variable name (letters, digits, underscores), and the variable must be set and hold the key alone.

Surrounding whitespace is stripped. What is left must be printable ASCII with no spaces, 1 to 4096 characters: a key with a byte-order mark inside it, a typographic quote or an accented letter is a `ConfigError`. No `ConfigError` names the value, the path or the variable, so a key passed where a path or a name belongs is not shown either.

The key is held only in memory. A response string that holds the active key (16 characters or more) is returned with it replaced by `<redacted>`. `repr`, `str` and `format` of a `Secret` and of a `Client` show `<redacted>`, a `Secret` cannot be pickled or copied, and no error message, log record or debug output holds the key. The transport builds its handlers at debug level 0, so a process-wide `http.client.HTTPConnection.debuglevel = 1` set for some other library never prints a request.

## Run keys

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

## Run keys: availability

The three run-key routes are beta-only today. Other deployments answer `404 unknown_route` (a `RequestRefused`), so every run-key test here runs offline, against answers written from the service's documented behaviour. A release note will say when run keys are live.

## Limits

`jevlin.rl` holds three helpers for training and evaluation runs: `AccountLimiter`, `RunBudget` and `RolloutTag`. The core client never imports them.

- **`AccountLimiter` is opt-in, and it serializes calls.** A `Client` uses it only when given `limiter=AccountLimiter()`. It allows one call in flight per bucket (search, read) per process, and starts a call only `min_interval_s` (1 to 3600 s, 1 by default) after the previous one in that bucket ended. An RL framework that runs many rollouts at once will queue them behind it, so pass it only if you want that.
- **The limiter and the caps are per process.** Neither sees another process of the same account. The service's own fair share, and its `Retry-After`, which the client honours, still decide: the limiter is courtesy spacing on top, not a replacement.
- **`RunBudget`** (`Client(gate=RunBudget(...))`) caps calls (`max_searches`, `max_reads`) and spend (`max_spend_micros`, against the `worst_case_micros` you give it for the next call). It reserves each call before it is sent, so threads cannot share out the last slot twice. Its count rule is the client's: a cache hit or a 4xx is not counted, while a 5xx or a call with no response is. Spend adds each attempt's reported `cost_micros`; a counted attempt that reports no cost (no response, a 5xx) adds its `worst_case_micros` instead, since it may have been charged. With `max_spend_micros`, `worst_case_micros` must give a positive bound for search and read (a kind capped at 0 calls may be left out), or construction raises `ValueError`. `RunBudget` is a client-side guard that is only as good as those bounds: a charge above its bound is still added, shown in `snapshot().overrun_micros`, and once spend reaches the cap no further call is sent. The hard cap is the service-side budget on the pinned run key (a call past it is `402 run_budget_exhausted`); it also counts a cache hit as a search, so the two counts can differ.

## Waits and retries

`RetryPolicy` defaults: the client waits up to 300 s for one `Retry-After` and 600 s in total per call; a longer `Retry-After` raises `RetryAfterTooLong`, and a call that would pass the total raises `RateLimitExhausted`. Both are `RateLimited`. A valid `Retry-After` is whole seconds and is never cut short, but it is a floor, not the exact wait: a 429 waits the larger of it and the back-off step, and a 5xx the larger of it and `base_wait_s` (so `Retry-After: 1` on a first 429 waits 2 s). Anything else (`nan`, a sign, a decimal, an HTTP date) is ignored and the client backs off 2, 4, 8, 16, then 30 s. One retry follows a 5xx; a second 5xx raises `ServerError`. Each `RetryPolicy` field is at most 86,400 s (one day), so no wait can pass the platform's sleep limit.

A call that gets no HTTP response (a timeout, a failed connection) is never retried: the request may have been served and charged. It raises `TransportError`.

Each attempt is cut at `timeout_s` (90 s by default), from opening the connection to the last byte of the response: a server, proxy or TLS handshake that trickles bytes cannot hold a call past it, and the attempt raises `TransportError`. A body that arrived in full by its `Content-Length` or its last chunk is returned even if the deadline passes just after; one that ends only when the server closes the connection is a `TransportError` then, since a cut looks the same. `timeout_s` is also the socket timeout of each read and write; it is above 0 and at most 3600 s. A name lookup or TCP connect still in progress when the deadline passes is not interrupted; the attempt ends as soon as it returns (the connect waits at most `timeout_s` for each address). On Windows a cut read ends when the next byte arrives; if the server goes silent instead, the socket timeout ends it, so one attempt can take up to about twice `timeout_s` there.

The transport speaks HTTPS only, verifies certificates, follows no redirect (a 3xx is an `UnexpectedResponse`), and reads at most 8 MiB of response (a larger one is an `UnexpectedResponse`). Anything else that goes wrong inside the transport is a `TransportError`: no exception from `urllib` or `http.client`, whose text could hold a header, reaches the caller.

The default transport honours `HTTPS_PROXY` and `NO_PROXY` (and, on macOS, the system proxy settings). Through a proxy the key travels only inside the TLS tunnel: the proxy sees `CONNECT api.jevlin.ai:443`, never the `Authorization` header, and the certificate is still checked against the Jevlin host (a TLS-intercepting proxy needs a certificate authority the system trusts). With `allow_loopback=True`, for a local stub, no proxy is used.

`UrllibTransport(opener=...)` accepts any opener, as a test seam. An injected opener carries its own TLS settings and its own deadline: the checks above and the per-attempt timer cover only the transport's built-in opener.

## Async

```python
import asyncio
from jevlin import AsyncClient

async def main() -> None:
    async with AsyncClient(max_concurrency=8) as client:  # the key in JEVLIN_API_KEY, as for Client()
        queries = ("example query one", "example query two")
        results = await asyncio.gather(*(client.search(q, as_of="2026-03-01T00:00:00Z") for q in queries))

asyncio.run(main())
```

`AsyncClient` takes `Client`'s parameters, with the same defaults (`base_url=DEFAULT_BASE_URL`, `key=None` for `JEVLIN_API_KEY`), and one more, `max_concurrency=8`; it builds one `Client` from them. `AsyncClient.from_client(client)` wraps one you built. `search`, `fetch`, `run_keys.mint`, `run_keys.list` and `run_keys.revoke` are coroutines with the synchronous methods' parameters. There is no async transport: each call runs the synchronous method in a thread of the client's own pool, never the event loop's default executor. The cutoff guard, the retries (their waits block a pool thread, not the loop), a limiter and a `RunBudget` gate work as they do on `Client`.

- **`max_concurrency`** (an int from 1 to 64, 8 by default) is the size of the client's pool: at most that many of its calls are in flight at once. It is per client, not per process or account. The service's fair share and its `Retry-After` still decide the real rate; for now, more concurrency than one client's means more clients, each with its own pool. A client given an `AccountLimiter` still runs one call per bucket at a time: the limiter, not the pool, bounds it.
- **Cancellation.** Cancelling a task that awaits a call does not stop its HTTP request: a call that has started runs to its end in its thread, its result is dropped, and the gate (a `RunBudget`) still records it. **A cancelled call may still be charged.** A call still waiting for a free thread when it is cancelled is never sent. A cancelled `run_keys.mint` that has started still mints: with `return_secret=True` the secret is dropped with the result, so revoke the key (find its id with `run_keys.list()`).
- **Closing.** `await client.aclose()`, or leaving `async with`, refuses new calls (`RuntimeError("AsyncClient is closed")`) and waits for the calls in flight to end, in another thread, so the loop is not blocked.

## Tools for agents and RL

`jevlin.tools` gives a model two tools, `search(query)` and `read(url)`: their JSON Schema definitions in three styles, and a JSON observation for each call. `ToolSet` takes a `Client`, `AsyncToolSet` an `AsyncClient` (its `call`, `search` and `read` are coroutines). Build one per episode or rollout: it holds that episode's counters.

OpenAI-style function calling:

```python
from jevlin import Client
from jevlin.tools import ToolSet

client = Client()  # the key in JEVLIN_API_KEY
tools = ToolSet(client, as_of="2026-03-01T00:00:00Z")  # one per episode
definitions = tools.definitions("openai")  # [{"type": "function", "function": {"name": "search", ...}}, ...]
# for each tool call in the model's reply: the arguments as the JSON text the model wrote
observation = tools.call(tool_call.function.name, tool_call.function.arguments)  # a compact JSON string
```

Anthropic tool use:

```python
definitions = tools.definitions("anthropic")  # [{"name": "search", "description": ..., "input_schema": ...}, ...]
# for each tool_use block: its input is a dict
observation = tools.call(block.name, block.input)
```

MCP: `tools.definitions("mcp")` gives `{"name", "description", "inputSchema"}` for each tool, and `tools.call(name, arguments)` answers a `tools/call`.

A rollout on a pinned run key (see Run keys), with the answer-key guard:

```python
from jevlin.rl import RolloutTag
from jevlin.tools import AnswerKeyGuard, ToolSet

worker = Client(key=KeySource.from_file("run-7.key"), pinned_as_of=cutoff)  # as in Run keys
tools = ToolSet(
    worker,  # dated at the run's cutoff: no as_of needed
    rollout=RolloutTag.for_run_key(minted.info, "q-17", "r-3"),
    guard=AnswerKeyGuard(),
)
```

- **Dated or live, decided when it is built.** Dated when the client is pinned (`pinned_as_of`, as for a run key) or `as_of` is given; with both they must be equal, else `ValueError`. Live only with `live=True` and neither. Neither is a `ValueError` ("a ToolSet is dated (a pinned client or as_of) or explicitly live=True"), so nobody gets live tools by accident; `live=True` on a dated set is a `ValueError` too.
- **The model cannot move the cutoff.** The schemas are `{"query": string}` and `{"url": string}`, each required, with `"additionalProperties": false`. The descriptions are fixed texts that name no cutoff, no particular date and no provider. A missing argument, an extra one, one of the wrong type, a repeated key in the JSON text or text that is not a JSON object is `invalid arguments` (nothing is sent and nothing counted). A query is at most 4,096 bytes; a URL is one http(s) URL of printable ASCII, at most 2,048 characters, that the client would send, with no percent-escape in its host.
- **Budgets.** `max_searches` (5 by default) and `max_reads` (3), each an int from 0 to 100. Past either, the observation is `{"status": "error", "error": "budget exhausted"}` and nothing is sent. A call refused for its budget or its arguments, or a read the answer-key guard refuses, is not counted against a budget; every other call is counted before it is sent, also when it then fails. `max_results` (10; 1 to 10) is what a search asks for and the most results an observation keeps. `read_chars` (6,000; 1 to 50,000) cuts a read's text; the request asks for at least 1,000 characters, the client's floor.
- **Observations.** A search: `{"search_id": "s1", "status": "ok" | "no_results" | "error", "query": ..., "results": [{"ref": "s1.r1", "title", "url", "snippet", "date": "YYYY-MM-DD" or null}], "error"?}`, the merged view's pages in order, numbered from 1, `date` the UTC day of the page's `published`. A read: `{"read_id": "p1", "ref": "p1", "status": "ok" | "no_content" | "blocked" | "error", "url", "title", "text", "error"?}`. A read that failed because the page was blocked is `blocked`; not saved at the cutoff, or not rendered, is `no_content`; another reason is `read failed: <reason>`; a page no search returned is `not a page that a search returned`. An unknown tool is `tool not available`.
- **What the model sees and what raises.** A tool call never raises for what the model sent. For what the service did, the model sees a short error: `transport error` (`TransportError`), `rate limited` (`RateLimited`, `RetryAfterTooLong`, `RateLimitExhausted`), `http <status>` (`ServerError`, `RequestRefused`) or `unreadable response` (`UnexpectedResponse`). What stops the run raises to you unchanged: `AuthError`, `SnapshotGuardError` (a possible leak never becomes model input), `ConfigError`, `CallCapReached`, `SpendCapReached`, a `ValueError` from your own arguments, and anything else. A pinned run key past its own budget on the service gets a `402`, an `AuthError`. To have the model see `budget exhausted` instead, keep `max_searches` and `max_reads`, summed over the tool sets that share the key, below the key's budget, with a margin for calls the service may count twice (a retried `5xx`). No observation holds an exception's text or a server's error message. The client's key, exactly as given, is replaced by `<redacted>` in every string of a response before an observation is built (the client's response scrub, for keys of 16 characters or more). A failed read's reason and an unknown page status appear only as `[a-z0-9_]`, at most 40 characters, and as `unknown` when the text holds the key in any case or split: the key's ASCII letters and digits in order with only other characters between them. Titles, snippets, URLs and page text are the service's, as a tool's answer must be: only the exact key is scrubbed from them (a case-changed or split copy is not), and any lone surrogate (valid JSON, not valid UTF-8) is replaced by `?` so that the observation always encodes.
- **The cutoff instant.** A dated search or read is also checked against the cutoff instant T, beyond the client's day guard. A page timed after T is dropped (a trailing `Z` or `z` reads as UTC). A time with no zone is read as UTC, and since it may have been written in a zone west of UTC, its page is dropped when that reading is 12 hours or less before T. A time with more than 6 fraction digits is cut to 6, and when a digit that is not zero was cut off, the page is dropped from 2 microseconds before T, since it might be after T. A timed value the filter cannot read (a date, any one character and a digit, then anything outside the package's one timestamp format, such as 24:00, a leap second, a zone name or a digit that is not ASCII) is dropped on every day. A page dated only by a day D (`YYYY-MM-DD`, `YYYY/MM/DD`, `YYYYMMDD`, `YYYY-Www-D`, `YYYYWwwD`, `YYYY-Www` or `YYYYWww` (a week alone counts as its last day) or `YYYY-DDD`, with or without one trailing `Z`) is dropped when D at 00:00Z is at or after T. So at a midnight cutoff a page dated that day is dropped (it can only come from T or later), while at a noon cutoff it is kept (it may come from that morning). A read of such a page is sent and counted, and its observation is `no_content`, as for a page not saved at the cutoff. The drops are counted in `stats().dropped_after_cutoff_instant`.
- **Known limits.** A provider that writes a date-only `published` as `T00:00:00Z` turns it into an exact instant, and a page at exactly the cutoff instant is kept: at a midnight cutoff such a page dated the cutoff's day is kept, where the same page written as a date only is dropped. A search can show a URL with non-ASCII characters (an IRI) that `read` then refuses as invalid arguments, as the client sends only ASCII URLs.
- **Counters.** `stats()` gives `ToolStats(searches, reads, dropped_after_cutoff_instant, dropped_answer_key, refused_answer_key)`. A `ToolSet` counts under a lock, so threads may share one. An `AsyncToolSet` checks and counts under an `asyncio.Lock` that is never held across the client call, so its calls run concurrently up to the client's `max_concurrency`.

## Answer-key sources

`AnswerKeyGuard` leaves benchmark answer sources out of what the model sees: a search drops a result whose URL or canonical URL it excludes (counted in `stats().dropped_answer_key`), and a read of such a URL is refused without being sent or counted against `max_reads` (`{"read_id": null, "ref": null, "status": "error", ..., "error": "source excluded"}`, counted in `stats().refused_answer_key`). A read whose returned page has a URL the guard excludes (a redirect or a shortener) gets the same observation; it was sent, so it counts against `max_reads`, and in `stats().dropped_answer_key`. It is **opt-in**: nothing uses it unless you pass `guard=AnswerKeyGuard()`. It is a heuristic for keeping answer keys out of RL training, **not a security boundary**: a page elsewhere that copies an answer is not caught.

The default rules, `DEFAULT_ANSWER_KEY_RULES`, are `(host, path_prefix)` pairs:

| host | path prefix |
|---|---|
| `huggingface.co` | `/datasets/` |
| `huggingface.co` | `/api/datasets/` |
| `datasets-server.huggingface.co` | (any) |
| `hf.co` | `/datasets/` |
| `github.com` | (any) |
| `gist.github.com` | (any) |
| `raw.githubusercontent.com` | (any) |
| `gist.githubusercontent.com` | (any) |
| `media.githubusercontent.com` | (any) |
| `kaggle.com` | (any) |
| `paperswithcode.com` | (any) |

A URL is excluded when it is http or https, its host is the rule's host or a subdomain of it, and its path starts with the prefix. The host is compared percent-decoded once (as browsers decode it), lowercased and IDNA-normalized, without one trailing dot, userinfo or port; the path percent-decoded, without dot segments or repeated slashes, lowercased. A URL that cannot be parsed (no host, a backslash, a host over 253 characters, one still escaped after decoding, or one the IDNA codec refuses) is excluded.

Three more forms are checked:

- **Wrapped URLs.** When a URL's path or query (percent-decoded) holds an http or https URL, as an archive copy or a redirect does, that URL is checked too. Archives often write it with one slash, `https:/`, which counts. More than 8 wrapped URLs in one URL are excluded.
- **Translation proxies.** A `*.translate.goog` host is also checked as the host it serves: in its labels `--` stands for a hyphen and `-` for a dot, so `github-com.translate.goog` is checked as `github.com`.
- **No scheme.** A search result URL with no scheme (`github.com/x`, `//github.com/x`) is checked as `https://` and that URL.

The defaults block all of `github.com`, which is broad: they also remove legitimate documentation and code. Narrow them with `rules=`, or add hosts with `extra=`:

```python
from jevlin.tools import AnswerKeyGuard

datasets_only = AnswerKeyGuard(
    rules=[
        ("huggingface.co", "/datasets/"),
        ("huggingface.co", "/api/datasets/"),
        ("datasets-server.huggingface.co", ""),
        ("hf.co", "/datasets/"),
    ]
)
more = AnswerKeyGuard(extra=[("example.org", "/answers/")])  # the defaults, and one host of yours
```

Each rule is checked when the guard is built: the host is a hostname (an IDN host in either form) and the prefix is empty or starts with `/`, else `ValueError`.
