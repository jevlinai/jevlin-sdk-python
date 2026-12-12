# Tools for agents and RL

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

A rollout on a pinned run key (see [Run keys](run-keys.md)), with the answer-key guard:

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
- **What the model sees and what raises.** A tool call never raises for what the model sent. For what the service did, the model sees a short error: `transport error` (`TransportError`), `rate limited` (`RateLimited`, `RetryAfterTooLong`, `RateLimitExhausted`), `http <status>` (`ServerError`, `RequestRefused`) or `unreadable response` (`UnexpectedResponse`). What stops the run raises to you unchanged: `AuthError`, `SnapshotGuardError` (a possible leak never becomes model input), `ConfigError`, `CallCapReached`, `SpendCapReached`, a `ValueError` from your own arguments, and anything else. A pinned run key past its own budget on the service gets a `402`, an `AuthError`. To have the model see `budget exhausted` instead, keep `max_searches` and `max_reads`, summed over the tool sets that share the key, below the key's budget, with a margin for calls the service may count twice (a retried `5xx`). No observation holds an exception's text or a server's error message. The client's key, exactly as given, is replaced by `<redacted>` in every string of a response before an observation is built (the client's response scrub, for keys of 16 characters or more). A failed read's reason and an unknown page status appear only as `[a-z0-9_]`, at most 40 characters, and as `unknown` when the text holds the key in any case or split: the key's ASCII letters and digits in order with only other characters between them. Titles, snippets, URLs and page text are the service's, as a tool's answer must be, with two changes. First, every copy of the key in them, and in the URL every read observation repeats, is replaced by `<redacted>`, for a key with at least 16 ASCII letters and digits: a copy is a span that holds those letters and digits in order, in any case, with only other characters between them, each character read as for a failed read's reason (so the Kelvin sign counts as `k` and `İ` as `i`). A tag such as `<b>` between two of them holds a letter, so it breaks a copy. Overlapping copies become one `<redacted>`, and a copy split around a `<redacted>` counts too: a text is read again after each replacement, at most 4 times, and becomes `<redacted>` whole when the last of those reads still finds a copy. A read's text is redacted before it is cut to `read_chars`; when it ends inside a copy, as a page the service cut at the length asked for can, that part is replaced too once it holds 4 or more of the key's letters and digits. A redacted URL may stop working, and a read of it is refused or fails. Other look-alike characters outside ASCII (fullwidth digits, Cyrillic letters) are not covered. Second, any lone surrogate (valid JSON, not valid UTF-8) is replaced by `?` so that the observation always encodes.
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
