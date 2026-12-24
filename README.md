<p align="center"><img src="https://docs.jevlin.ai/img/jevlin-logo.png" alt="jevlin" width="220"></p>
<p align="center">
  <a href="https://pypi.org/project/jevlin/"><img src="https://img.shields.io/pypi/v/jevlin?label=pypi&color=3775a9" alt="PyPI"></a>
  <a href="https://github.com/jevlinai/jevlin-sdk-python/blob/main/.github/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/jevlinai/jevlin-sdk-python/ci.yml?branch=main&label=ci" alt="ci"></a>
  <a href="https://github.com/jevlinai/jevlin-sdk-python/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="license"></a>
  <a href="https://jevlin.ai"><img src="https://img.shields.io/badge/jevlin.ai-site-111" alt="jevlin.ai"></a>
</p>

**SuperSearch for Python, agents and RL.** jevlin gives your code and your agents one web search that asks several search engines at once and returns a single merged list, with every result naming the engines that found it.

On the hosted service one call can ask multiple engines such as Exa, Brave, Parallel, Keenable, Perplexity, Serper and TinyFish, depending on the tier you choose. One account and one key cover all of them: the router holds the engine keys, so you need none of your own.

The Python package adds what training and evaluation need: dated search, which returns the web as it was at a cutoff and refuses anything from after it, and ready-made search and read tools for agents and RL, with examples for OpenAI tool calls, MCP, TRL and veRL and an environment for verifiers. The MCP example and the verifiers environment have been run against the live service; the OpenAI, TRL and veRL examples are checked offline only. It uses the standard library only, on Python 3.11 or later. For coding agents such as Claude Code, Cursor and Codex, use the [jevlin CLI](https://docs.jevlin.ai/quickstart). Plans and prices are at [jevlin.ai](https://jevlin.ai).

## How do I install it?

```
pip install jevlin
```

If you already have it, `pip install --upgrade jevlin` gets the newest version. Without `--upgrade`, pip keeps the one you have, and the package does not tell you about a new one. [CHANGELOG.md](https://github.com/jevlinai/jevlin-sdk-python/blob/main/CHANGELOG.md) says what each version changed. If you use dated search, stay current: releases have made its cutoff check stricter.

On macOS, a Python from the python.org installer needs its "Install Certificates" step run once; [Getting started](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/getting-started.md#install) says why.

## How do I run a first search?

Set `JEVLIN_API_KEY` to a key from https://platform.jevlin.ai, then:

```python
from jevlin import Client

result = Client().search("example query", view="merged")
for page in result.merged:
    print(page.url, sorted({found.provider for found in page.found_by}))
```

`found_by` needs jevlin 0.2.2 or later.

[Getting started](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/getting-started.md#keys) has the other ways to give the client a key, and the rules a key must meet.

## What does `search` do?

`client.search(query)` sends one query to several search engines at once and returns one `SearchResult`:

- **`result.candidates`**: one `Candidate` per engine in the search, with its `provider` name, its `status` (`"ok"` when it answered) and its `citations`, the pages it found. Each citation has a `url`, a `title`, a `snippet` and, when the engine gave one, `published`.
- **`result.request_id`**: the id of the whole search, one per call, to find it again on the platform or to quote when you report a problem.
- **`result.usage`**: what the call cost (`cost_micros`, in millionths of a dollar), whether the service answered it from its cache, and how long it took.

The keyword arguments decide how the search runs:

- **`tier`**: `"fast"`, `"balanced"` or `"max"`, how widely the search goes. The tier section below helps you choose, and says what happens when you leave it out.
- **`providers`**: a list of engine names, to run exactly those instead of the tier's choice. Use it when you need one particular index, or want to compare engines. The service refuses it on `fast`, and refuses a name it does not know; the [API reference](https://docs.jevlin.ai/api/search#tiers-and-providers) lists the names.
- **`max_results`**: how many results to ask of each engine. Leave it out for the tier's default; lower it to keep what an agent reads short, or raise it for more from each engine (the service caps it).
- **`view="merged"`**: adds `result.merged`, one entry per page across every engine that answered, each with the engines that found it (`found_by`) and a `source_id` that `fetch` reads. Use it when you want one list to read or cite, instead of each engine's own.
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

## What else can a key call?

- **`client.account()`**, **`client.limits`** (`get`, `set`) and **`client.fast_sets()`**: the key and its account, your own spend caps and the fast presets.
- **`client.traces`** (`list`, `get`) and **`client.feedback(trace_id, events)`**: your stored requests, and labels on their results. No date guard covers a trace.
- **`client.rollouts`**: outcomes, the summary, the export and managed rollouts.
- **`client.run_keys`** (`mint`, `list`, `revoke`): keys pinned to one cutoff.

`AsyncClient` has the same calls as coroutines.

## Which tier should I use?

| tier | what it asks | choose it |
|---|---|---|
| `fast` | A preset of the quickest indexes. | For routine lookups, when speed matters most. It cannot run a dated search: the service refuses one (`RequestRefused`, status 422). |
| `balanced` | Four engines: Exa, Brave, Parallel and Keenable. | For most searches: when you want more than one independent source, or a `fast` search came back thin. |
| `max` | Every core engine, with more results from each. | When agreement between independent engines matters. |

Leave `tier` out and the service applies your key's default, which is `balanced` for a key with none of its own. A dated search runs on `balanced` or `max`. [Providers and tiers](https://docs.jevlin.ai/concepts/providers-and-tiers) has what each tier runs and what it costs.

## Where is the rest?

- [Getting started](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/getting-started.md): install, keys and `KeySource`, the first call.
- [Search](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/search.md): every parameter of `search`, the fields of its result, and `fetch`.
- [Dated search](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/dated-search.md): the cutoff check, `DatedGuard`, date evidence, saved copies, `use` and `undated`.
- [Run keys](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/run-keys.md): keys pinned to one cutoff for a training run, and the `jevlin.rl` helpers.
- [Rollouts](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/rollouts.md): outcomes and rewards, the summary, the export, and managed rollouts.
- [Account, limits, traces and feedback](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/account.md): the account, spend caps, fast presets, your stored requests and labels on them.
- [Tools for agents and RL](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/tools.md): `ToolSet` and `AsyncToolSet`, their observations and budgets, and the answer-key guard.
- [Async](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/async.md): `AsyncClient`, its concurrency, cancellation and closing.
- [Errors and limits](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/errors-and-limits.md): the exceptions, retries and waits, timeouts and the transport.
- [RL frameworks](https://github.com/jevlinai/jevlin-sdk-python/blob/main/docs/rl-frameworks.md): examples for OpenAI tool calls, MCP, TRL and veRL, and an environment of dated questions.
- [CHANGELOG.md](https://github.com/jevlinai/jevlin-sdk-python/blob/main/CHANGELOG.md): what changed in each release.
- [SECURITY.md](https://github.com/jevlinai/jevlin-sdk-python/blob/main/SECURITY.md): how to report a vulnerability.
- [CONTRIBUTING.md](https://github.com/jevlinai/jevlin-sdk-python/blob/main/CONTRIBUTING.md): how to propose a change.
- The Jevlin documentation is at https://docs.jevlin.ai, and the HTTP API reference at https://docs.jevlin.ai/api.

The guides follow `main`. For the docs of an older release, read the repository at that release's tag on GitHub.
