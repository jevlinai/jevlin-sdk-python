# Search

`Client.search` sends one query to several search engines at once; `Client.fetch` reads pages a search returned, in full. `AsyncClient` has both as coroutines, with the same parameters ([Async](async.md)). When to reach for each search parameter is on the [front page](../README.md#what-does-search-do); this page has what the client accepts, what comes back, and `fetch`.

## The parameters of `search`

```python
from jevlin import Client

client = Client()
result = client.search(
    "example query",
    tier="balanced",
    providers=["provider-a", "provider-b"],
    max_results=5,
    view="merged",
)
```

Every parameter after the query is keyword-only, and each is sent only when you give it. The client checks each one before anything is sent: a value it refuses is a `ValueError`, whose message names the parameter and never the value.

| parameter | what the client accepts |
|---|---|
| `query` | A string with something other than white space in it, at most 4,096 bytes as UTF-8. |
| `tier` | `"fast"`, `"balanced"` or `"max"`. |
| `providers` | A non-empty list or tuple of non-empty names, such as `"exa"`, `"brave"` or `"keenable"`. A single string is refused, not split into letters. |
| `max_results` | An `int`, 0 or more. The service applies its own range. |
| `view` | `"merged"`, the one view. |
| `as_of` | A cutoff. The forms it takes are under [The cutoff check](dated-search.md#the-cutoff-check); it is sent as UTC, as `2026-03-01T00:00:00Z`. |
| `undated` | `"keep"` or `"drop"`, on a dated call only ([Dated search](dated-search.md#date-evidence-and-undated-results)). |
| `use` | `"training"`, `"evaluation"` or `"serving"`, on a dated call only ([Dated search](dated-search.md#saved-copies-evidence-and-use)). |
| `guard` | A `DatedGuard` ([Dated search](dated-search.md#which-providers-may-answer-datedguard)). |
| `rollout` | A mapping of `question_id`, `rollout_id` and, if you like, `group_id`, each 1 to 128 characters of `[A-Za-z0-9._:-]`. `jevlin.rl.RolloutTag(...).to_wire()` builds one. |
| `rollout_handle`, `tool_id` | A [managed rollout](rollouts.md#managed-rollouts)'s handle (`rh_` and 32 hex digits) and your id for this operation (1 to 128 characters of `[A-Za-z0-9._:-]`). Both or neither. |

A `rollout` tag changes nothing about the search: the service keeps it with the call, so a training run's searches can be read back per rollout ([Rollouts](https://docs.jevlin.ai/api/rollouts)). The HTTP API takes more fields than these, such as filters and the merged view's window; this client sends only the ones above, and the [API reference](https://docs.jevlin.ai/api/search#request-fields) has the rest.

## What a search returns

A `SearchResult`, frozen like every result type here:

| field | what it holds |
|---|---|
| `request_id` | The search's id: the answer's `request_id`, else its `X-Request-Id` header, else `None`. |
| `candidates` | A tuple of `Candidate`, one per engine in the search. |
| `merged` | A tuple of `MergedPage`, with `view="merged"`; empty without it. |
| `usage` | `Usage(cost_micros, cache_hit, latency_ms)`, or `None` when the answer had none. |
| `as_of` | On a dated search, the cutoff it was served at, as a UTC `datetime`; `None` on a live search. |
| `filters_applied` | On a dated search, the cutoff check's counts ([Dated search](dated-search.md#date-evidence-and-undated-results)). |
| `use` | What the service says the answer was served for ([Dated search](dated-search.md#saved-copies-evidence-and-use)). |
| `raw` | The whole answer as a read-only mapping, for a field this package does not type, such as `decision` or a merged page's `votes`. |

- **`Candidate`**: `provider`; `kind`, as the service sends it (`"retrieval"` for ranked results, `"answer"` for prose); `status`, a plain string, `"ok"` or the reason the engine has nothing (treat a value you do not know as nothing usable); `citations`, a tuple of `Citation`; and `answer`, an answer engine's prose or `None`.
- **`Citation`**: `url`, `title`, `snippet`, `published`, and on a dated search `date_evidence` and `saved_at`.
- **`MergedPage`**: `url` (the one to cite), `title`, `snippet` (the page's first excerpt), `published`, `date_evidence`, `canonical_url` (the key the page was merged under: never cite it), `source_id` (what `fetch` reads) and `found_by` (new in 0.2.2), a tuple of `FoundBy`, one for each engine's listing of the page, in the service's order. `found_by` is empty when the service sent none.
- **`FoundBy`**: `provider`, the engine's name as on a `Candidate`; `rank`, that engine's own 1-based rank for the page; and `form`, which wording of the query listed it: `None` for the query itself, n for the n-th entry of the HTTP API's `search_queries`, which this client does not send. A rank or form the service sent malformed is `None`, and a listing with no engine name is left out.

A `published` is an aware UTC `datetime` when the service wrote a `YYYY-MM-DD` date (read as 00:00 UTC) or that date with a time and a zone, and `None` otherwise; a `saved_at` is the same, but needs the time. The cutoff check reads more forms than these ([The cutoff check](dated-search.md#the-cutoff-check)). A text field the service left out is `""` for a citation's or a merged page's `title` and `snippet` and for a candidate's `kind` and `status`, and `None` everywhere else.

## Reading a page: `fetch`

```python
from jevlin import Client

client = Client()
result = client.search("example query", view="merged")
pages = [page.source_id or page.url for page in result.merged[:2]]
read = client.fetch(pages, max_chars=4000)
for page in read.pages:
    print(page.status, page.url, (page.text or "")[:200])
```

`client.fetch(pages)` reads one to five pages, each named by a URL or by a `source_id` from a merged view. Every parameter after `pages` is keyword-only:

| parameter | what the client accepts |
|---|---|
| `pages` | A list or tuple of 1 to 5 different strings, each a `source_id` (`s_` and 32 hex digits) or an `http` or `https` URL of printable ASCII, with a host, no spaces and no user info. |
| `max_chars` | An `int` from 1,000 to 50,000: how many characters of each page to return. |
| `offset` | An `int`, 0 or more: where in each page's text to start. Send a page's `next_offset` to read on. |
| `as_of`, `use`, `guard`, `rollout`, `rollout_handle`, `tool_id` | As for `search`. A dated read is under [Dated reads](dated-search.md#dated-reads). |

A `FetchResult` has `request_id`, `as_of`, `usage`, `raw` and `use` as a search does, and `pages`, a tuple of `FetchedPage`:

- `status`, a plain string: `"ok"`, or another value that says why the page has no text (`"failed"` comes with a `reason`). The call succeeds whatever its pages say.
- `url`, `source_id`, `title` and `provider`, as the service sent them.
- `text`, the slice of the page's text; `offset`, where it starts; `next_offset`, where to read on (`None` at the end of the page); and `content_length`.
- On a dated read, what the service knows about the copy it read: see [Saved copies, evidence and `use`](dated-search.md#saved-copies-evidence-and-use).

The service reads only pages your own recent searches returned. [Read a page in full](https://docs.jevlin.ai/api/fetch) has each status and reason, and what a read costs.
