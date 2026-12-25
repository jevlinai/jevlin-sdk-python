# jevlin-dated-search

An environment for evaluating and training agents on dated questions. Each of the 46 questions is about an event decided between January and May 2026, and each has a date, `as_of`, before the answer was known. The agent answers with web search and page reads limited to that date, through the [`jevlin`](../../README.md) client's dated tools.

## What it measures

Every answer was decided after its question's `as_of`, so nothing published by that date states it. A correct answer through dated search can therefore come from one of four places:

- **a leak**: the search or a page read returned something from after `as_of`;
- **model memory**: the policy model already knew the answer from its training data;
- **inference**: the answer follows from what was public by `as_of`, such as an interest rate that then stayed unchanged;
- **a guess**: a yes/no or multiple-choice question can be right by chance.

The **no-search baseline** helps to separate them. It gives the same model the same prompt with no tools. A question the baseline also answers correctly is one the model knows, can work out or can guess. A question it gets right only with search is a place to look for a leak, not proof of one: read what the search returned. Run both with the same model.

## The task set

`jevlin_dated_search/data/tasks.jsonl`, described in [DATA.md](DATA.md): the fields, the licence (CC BY 4.0 for the task text), how the file is made, the counts and the caveats. Each question has one of four answer types: yes/no, a choice from a list, a number (with a tolerance) or a year.

**Publishing the 46 questions and their gold answers makes them public, and takes them out of any held-out pool.** They are no longer a held-out evaluation set for anyone: a model trained after publication may have seen them.

## One episode

1. **The prompt** (`render_prompt(item)`) holds only the question, the choices (for a choice question), the `as_of` date and the answer format for the question's type. It never holds the gold answer, the sources, the event or resolution dates, the reason the answer was unknowable, the category or the id. It ends by asking for a final line `ANSWER: <your answer>`. The prompt is the same with and without tools.
2. **The tools** (`Settings().tools(item, client)`) are `search(query)` and `read(url)` from `jevlin.tools.ToolSet`, in dated mode:
   - The cutoff is the start of the item's `as_of` day, UTC (`2026-02-28T00:00:00Z` for `as_of` 2026-02-28). It comes from the item: no tool takes a date, and an argument outside a tool's schema is refused without a call. A search result or page published after the cutoff is dropped; one from a later day stops the episode with `SnapshotGuardError`, raised to you, never shown to the model.
   - At most 4 searches and 2 page reads per episode by default (`max_searches`, `max_reads`). Past either, the tool answers `budget exhausted` and sends nothing.
   - The answer-key guard is on by default (`answer_key_guard=True`). A search result on a benchmark or dataset host (GitHub, Hugging Face datasets, Kaggle, Papers with Code) is dropped, and a read of one is refused unsent.
   - With `search=False` there are no tools: the no-search baseline.
3. **The reward** (`reward(item, final_reply)`) is 1.0 or 0.0, with no judge model. The answer is the text after `ANSWER:` on the **last** line of the final reply that starts with it (any letter case), stripped. A reply with no such line scores 0.0.

## Scoring

`scoring.score(item, answer)` is the task set's reference scorer:

- **Normalisation** (yes/no and choice): Unicode case folding, accents folded ("António" = "Antonio"), apostrophes dropped ("People's" = "Peoples"), other punctuation and symbols read as spaces ("Saint-Germain" = "Saint Germain"), white space collapsed.
- **yes/no:** after normalisation the answer is exactly `yes`, `y` or `true` for yes, or `no`, `n` or `false` for no. "yes, it did" scores 0.
- **choice:** a normalised exact match with the gold. A partial name, or another choice, scores 0.
- **number:** exactly one number, within the tolerance (`abs`: |answer − gold| ≤ x; `rel`: |answer − gold| ≤ y·|gold|). Thousands separators, `%` and units are allowed ("406,771 km", "3.75%"); two numbers ("3.5 to 3.75") score 0.
- **year:** exactly one four-digit year, equal to the gold ("February 9, 1987" counts as 1987).

## Running it with verifiers

The package is a [verifiers](https://github.com/PrimeIntellect-ai/verifiers) 0.5.1 taskset with the id `jevlin-dated-search`. It brings no harness of its own: run it with verifiers' stock `null` harness, a chat loop that offers the model the two tools. verifiers' defaults are the `bash` harness and a Prime sandbox, so choose the harness and a local runtime in the config:

```
vf-run jevlin-dated-search \
  --env.agent.harness.id null \
  --env.agent.runtime.type subprocess \
  --env.taskset.task.tools.key-file /path/to/jevlin.key \
  -m <model> -n 5
```

The same from Python:

```python
import verifiers.v1 as vf

config = vf.resolve_env_config({
    "taskset": {"id": "jevlin-dated-search", "task": {"tools": {"key_file": "/path/to/jevlin.key"}}},
    "agent": {"harness": {"id": "null"}, "runtime": {"type": "subprocess"}},
})
env = vf.load_environment(config)  # a SingleAgentEnv over the 46 tasks
```

Both forms were checked offline: the command with `vf-run --dry-run`, which resolves the config and writes it without running anything, and the Python lines as written.

The options, under `"task"` in Python, and under `--env.taskset.task.` on the command line with `-` for `_` (`tools.key-file`):

- `search` (default on). Off: the no-search baseline, the same task and prompt with no tools and no key needed.
- `tools.key_file`: the path of the Jevlin key file (mode 0600, the key alone on one line). Required with search on.
- `tools.max_searches` (default 4) and `tools.max_reads` (default 2), each from 0 to 100, per rollout.
- `tools.answer_key_guard` (default on).

**The key must be a file under verifiers.** Each rollout's tools run in a server process of its own, and verifiers drops every environment variable whose name contains `API_KEY` from that process, so `JEVLIN_API_KEY` never reaches it. The config holds the key file's path, never the key: the server reads the key from the file when it sets up the rollout's tools, and the key stays in the client's `Secret`.

**The key file is checked when the run starts.** Before any rollout, the environment makes `tools.key_file` an absolute path (`~` expanded, a relative path taken from the directory you start the run in) and checks the file with `jevlin`'s rules: it must exist, be a regular file and not a symlink, and be readable by its owner alone. A file that fails stops the run there with a `ConfigError` whose text names neither the path nor the key. Each tool server gets the absolute path, since it runs in a working directory of its own. The check runs again as each rollout's tool server is built.

**One rollout.**

- The task's prompt is `render_prompt(item)`, as the user message, with no system prompt.
- With search on, the rollout gets its own tool server (`toolset.py`), with one `ToolSet` dated at the item's `as_of`. The model sees `search` and `read` with the tool layer's own descriptions, and neither takes a date.
- The reward, `correct`, is `reward(item, final_reply)`, 1.0 or 0.0. Two metrics count the searches and reads sent.
- An error the tool layer raises to the operator stops the rollout: a refused key, a result from a later day (`SnapshotGuardError`), a configuration error. The model gets `episode stopped` and none of the error's text. The rollout ends before its next model call, unscored, and its trace is marked `dropped`, which tells a trainer to leave it out of reward means and training batches. **`vf-run` does not leave it out:** the mean it prints counts a dropped rollout as 0 and its episode as ok (verifiers 0.5.1). Before you use that mean, look for `dropped=` in the log or a `dropped` that is not null in `traces.jsonl`.

**Network on your machine.** Setting up the stock `null` harness needs network access: before its first rollout, it installs its chat program's dependencies with `uv` (and installs `uv` if it is missing). The tool server reaches only the Jevlin API.

**Platforms.** `uv.lock` covers CPython on Linux and macOS. Windows and PyPy are not locked.

**One small live run has been made** (2026-12-23), with `vf-run`, the `null` harness, a small hosted model and the live Jevlin API: three questions with search, the same three without, and three with a refused key. The first six rollouts finished, and their six searches returned nothing dated after the cutoff; the refused key stopped the other three. The model never chose to read a page, so `read` has not run through the harness. It answered the same two of three with and without search, so the run shows that the environment works and nothing about what search adds. The automated tests are offline (see [Tests](#tests)), and none runs a rollout through a harness.

## Running it with your own agent loop

```python
from jevlin_dated_search import Settings, load_tasks, render_prompt, reward

settings = Settings(key_file="/path/to/jevlin.key")  # a file only you can read; without it, JEVLIN_API_KEY
client = settings.client()
for item in load_tasks():
    tools = settings.tools(item, client)  # a new tool set per episode; None when search=False
    prompt = render_prompt(item)
    # your agent loop: offer tools.definitions("openai") (or "anthropic", or "mcp") to the model,
    # answer each tool call with tools.call(name, arguments), and take the final reply
    final_reply = run_agent(prompt, tools)
    print(item["id"], reward(item, final_reply))
```

`Settings(search=False)` runs the no-search baseline. The other options: `max_searches` and `max_reads` (each 0 to 100), `answer_key_guard` and `key_file`.

Here the key is read from `key_file` (mode 0600, the key alone on one line) or, without one, from `JEVLIN_API_KEY`. It lives only in the client's `Secret`: `Settings` holds the file's path, never the key, and no prompt, observation or log record holds it.

These parts depend only on the standard library and `jevlin`, and import without verifiers.

**Run keys** are not supported here. A run key pins one cutoff, so each `as_of` in the set would need a key of its own. The environment uses one ordinary key and passes each item's cutoff with every call.

## Costs per rollout

Stated as calls, with no prices:

- **Search mode:** at most `max_searches` dated searches and `max_reads` dated page reads, 6 Jevlin calls with the defaults. A call refused for its budget, its arguments or the answer-key guard is not sent. One rollout of each of the 46 questions makes at most 276 calls (184 searches and 92 reads).
- **Baseline:** no Jevlin calls.
- **Model calls:** one per agent turn, as the harness or your agent loop runs them. No judge model is called.

## The usable window

Jevlin's dated search reaches back 365 days. An item is usable only while its `as_of` is within the last 365 days: the earliest items (`as_of` 2026-01-15) stop being usable after 2027-01-15, and the latest (`as_of` 2026-04-30) after 2027-04-30. **Refresh the set before January 2027** with questions about later events (see [DATA.md](DATA.md)).

## The training-cutoff caveat

The policy model's training data must end before these events (January to May 2026). Otherwise a correct answer may be memory. Check the model's training cutoff before looking for a leak behind a correct answer, and run the no-search baseline with the same model. The rate-decision and climate-month questions are weaker leak signals than the others (see [DATA.md](DATA.md)).

## Recorded results

`results/` holds the per-question results of one recorded experiment on these 46 questions, described in [results/README.md](results/README.md). The experiment had four conditions: live search, dated search, dated search with a run key, and no search. This environment runs two of them, dated search and the no-search baseline. It has no live-search mode and does not support run keys, so the other two cannot be rerun here. An exact rerun is not possible in any case: live results change, and an archive's coverage can change too.

## Layout

| Path | What it is |
|---|---|
| `jevlin_dated_search/tasks.py` | Loading the tasks, the copy rule and the cutoff |
| `jevlin_dated_search/prompt.py` | The prompt, the answer line and the reward |
| `jevlin_dated_search/scoring.py` | The reference scorer |
| `jevlin_dated_search/dated_tools.py` | `Settings` and each episode's tools |
| `jevlin_dated_search/environment.py` | The verifiers taskset, task, reward and metrics |
| `jevlin_dated_search/toolset.py` | The verifiers tool server: `search` and `read` per rollout |
| `jevlin_dated_search/data/tasks.jsonl` | The 46 questions |
| `results/results.json` | Per-question results of one recorded experiment on the 46 questions, described in [results/README.md](results/README.md) |
| `scripts/copy_tasks.py` | Writes the task file from the full task-set file |
| `uv.lock` | The locked dependencies, for CPython on Linux and macOS |
| `tests/` | The tests, against a fake Jevlin API |

## Tests

From the repository root, with the `jevlin` package on the path:

```
PYTHONPATH=src python -m unittest discover -s environments/jevlin_dated_search/tests -t environments/jevlin_dated_search
```

The tests make no network call: a tripwire refuses any connection, and every Jevlin call goes to a fake API that answers with placeholder pages. They cover the task file, the prompt, the answer line, the scorer, the cutoff of every call, the answer-key guard, the key, and whole episodes with a scripted model.

`tests/test_verifiers.py` runs only where verifiers imports, and skips otherwise. Run with verifiers 0.5.1 on the path, it checks that verifiers' own loader finds the taskset and loads the 46 tasks; that the key file's path reaches each tool server absolute, and that a missing file, one others can read or a symlink is refused before any rollout; that the tool server's tools send each item's cutoff, keep the budget and the guard over the fake API, and answer exactly as the tool layer does; that an operator error, or a server whose setup never ran, stops the rollout and shows the model nothing; and the reward, metrics and stop on finished traces. It runs no rollout: the harness's setup needs network.
