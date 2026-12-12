# jevlin

A Python client for the Jevlin API: web search across several engines at once, page reads, and dated search, which returns the web as it was saved at a cutoff and refuses any answer from after it. It uses the Python standard library only (Python 3.11 or later): `Client` for ordinary code, `AsyncClient` for asyncio. `jevlin.tools` gives an agent or RL framework a dated `search` and `read` tool, with no adapter code.

## How do I install it?

```
pip install jevlin
```

On macOS, a Python from the python.org installer needs its "Install Certificates" step run once; [Getting started](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/getting-started.md#install) says why.

## How do I run a first search?

Set `JEVLIN_API_KEY` to a key from https://platform.jevlin.ai, then:

```python
from jevlin import Client
print(Client().search("example query").candidates)
```

[Getting started](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/getting-started.md#keys) has the other ways to give the client a key, and the rules a key must meet.

## What does `search` do?

`client.search(query)` sends one query to several search engines at once and returns one `SearchResult`:

- **`result.candidates`**: one `Candidate` per engine in the search, with its `provider` name, its `status` (`"ok"` when it answered) and its `citations`, the pages it found. Each citation has a `url`, a `title`, a `snippet` and, when the engine gave one, `published`.
- **`result.request_id`**: the id of the whole search, one per call, to find it again on the platform or to quote when you report a problem.
- **`result.usage`**: what the call cost (`cost_micros`, in millionths of a dollar), whether the service answered it from its cache, and how long it took.

The keyword arguments decide how the search runs:

- **`tier`**: `"fast"`, `"balanced"` or `"max"`, how widely the search goes. [Which tier should I use?](#which-tier-should-i-use) helps you choose, and says what happens when you leave it out.
- **`providers`**: a list of engine names, to run exactly those instead of the tier's choice. Use it when you need one particular index, or want to compare engines. The service refuses it on `fast`, and refuses a name it does not know; the [API reference](https://docs.jevlin.ai/api/search#tiers-and-providers) lists the names.
- **`max_results`**: how many results to ask of each engine. Leave it out for the tier's default; lower it to keep what an agent reads short, or raise it for more from each engine (the service caps it).
- **`view="merged"`**: adds `result.merged`, one entry per page across every engine that answered, each with a `source_id` that `fetch` reads. Use it when you want one list to read or cite, instead of each engine's own.
- **`as_of`**: a cutoff, as an aware `datetime` or an RFC 3339 string with `Z` or an offset. The search returns the web as it was saved at or before then. Use it to evaluate or train an agent on questions whose answers came later; the next section shows one.

[Search](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/search.md) has every parameter, what the client checks before it sends anything, every field of the result, and `fetch`, which reads a page in full.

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

The client checks every dated answer before you see it: an answer served at another cutoff, or holding a page published after the cutoff's UTC day, raises `SnapshotGuardError` instead of returning. `undated="drop"` asks the service to leave out the pages it cannot date. [Dated search](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/dated-search.md) has the exact rules, page reads at a cutoff, date evidence, saved copies and `use`.

## Which tier should I use?

| tier | what it asks | choose it |
|---|---|---|
| `fast` | A preset of the quickest indexes. | For routine lookups, when speed matters most. It cannot run a dated search: the service refuses one (`RequestRefused`, status 422). |
| `balanced` | Four of the hosted service's core engines. | For most searches: when you want more than one independent source, or a `fast` search came back thin. |
| `max` | Every core engine, with more results from each. | When agreement between independent engines matters. |

Leave `tier` out and the service applies your key's default, which is `balanced` for a key with none of its own. A dated search runs on `balanced` or `max`. [Providers and tiers](https://docs.jevlin.ai/concepts/providers-and-tiers) has what each tier runs and what it costs.

## Where is the rest?

- [Getting started](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/getting-started.md): install, keys and `KeySource`, the first call.
- [Search](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/search.md): every parameter of `search`, the fields of its result, and `fetch`.
- [Dated search](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/dated-search.md): the cutoff check, `DatedGuard`, date evidence, saved copies, `use` and `undated`.
- [Run keys](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/run-keys.md): keys pinned to one cutoff for a training run (their routes are beta-only today), and the `jevlin.rl` helpers.
- [Tools for agents and RL](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/tools.md): `ToolSet` and `AsyncToolSet`, their observations and budgets, and the answer-key guard.
- [Async](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/async.md): `AsyncClient`, its concurrency, cancellation and closing.
- [Errors and limits](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/errors-and-limits.md): the exceptions, retries and waits, timeouts and the transport.
- [RL frameworks](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/rl-frameworks.md): examples for OpenAI tool calls, MCP, TRL and veRL, and an environment of dated questions.
- [CHANGELOG.md](https://github.com/jevlinai/jevlin-sdk-python/blob/main/CHANGELOG.md): what changed in each release.
- [SECURITY.md](https://github.com/jevlinai/jevlin-sdk-python/blob/main/SECURITY.md): how to report a vulnerability.
- [CONTRIBUTING.md](https://github.com/jevlinai/jevlin-sdk-python/blob/main/CONTRIBUTING.md): how to propose a change.
- The Jevlin documentation is at https://docs.jevlin.ai, and the HTTP API reference at https://docs.jevlin.ai/api.

The guides follow `main`. For the docs of an older release, read the repository at that release's tag on GitHub.
