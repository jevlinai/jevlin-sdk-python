# jevlin-dated-search

An environment for evaluating and training agents on dated questions. Each of the 46 questions is about an event decided between January and May 2026, and each has a date, `as_of`, before the answer was known. The agent answers with web search and page reads limited to that date, through the [`jevlin`](../../README.md) client's dated tools.

## What it measures

Every answer was decided after its question's `as_of`, so nothing published by that date states it. An agent that answers correctly through dated search alone therefore points to one of two things:

- **a leak**: the search or a page read returned something from after `as_of`;
- **model memory**: the policy model already knew the answer from its training data.

The **no-search baseline** separates the two. It gives the same model the same prompt with no tools. A question the baseline also answers correctly is one the model knows; a question it gets right only with search points to a leak. Run both with the same model.

## The task set

`jevlin_dated_search/data/tasks.jsonl`, described in [DATA.md](DATA.md): the fields, the licence (CC BY 4.0 for the task text), how the file is made, the counts and the caveats. Each question has one of four answer types: yes/no, a choice from a list, a number (with a tolerance) or a year.

**Publishing the 46 questions and their gold answers makes them public.** They are no longer a held-out evaluation set for anyone: a model trained after publication may have seen them.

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

## Running it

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

The key is read from `key_file` (mode 0600, the key alone on one line) or, without one, from `JEVLIN_API_KEY`. It lives only in the client's `Secret`: `Settings` holds the file's path, never the key, and no prompt, observation or log record holds it.

These parts depend only on the standard library and `jevlin`, and work with any agent loop. The project also declares `verifiers` 0.5.0, for the `verifiers` entry point that wraps them; that entry point is not in this version yet.

**Run keys** are not supported here. A run key pins one cutoff, so each `as_of` in the set would need a key of its own. The environment uses one ordinary key and passes each item's cutoff with every call.

## Costs per rollout

Stated as calls, with no prices:

- **Search mode:** at most `max_searches` dated searches and `max_reads` dated page reads, 6 Jevlin calls with the defaults. A call refused for its budget, its arguments or the answer-key guard is not sent. One rollout of each of the 46 questions makes at most 276 calls (184 searches and 92 reads).
- **Baseline:** no Jevlin calls.
- **Model calls:** one per agent turn, as your agent loop sets them. No judge model is called.

## The usable window

Jevlin's dated search reaches back 365 days. An item is usable only while its `as_of` is within the last 365 days: the earliest items (`as_of` 2026-01-15) stop being usable after 2027-01-15, and the latest (`as_of` 2026-04-30) after 2027-04-30. **Refresh the set before January 2027** with questions about later events (see [DATA.md](DATA.md)).

## The training-cutoff caveat

The policy model's training data must end before these events (January to May 2026). Otherwise a correct answer may be memory, not a leak. Check the model's training cutoff before reading a correct answer as a leak, and run the no-search baseline with the same model. The rate-decision and climate-month questions are weaker leak signals than the others (see [DATA.md](DATA.md)).

## Layout

| Path | What it is |
|---|---|
| `jevlin_dated_search/tasks.py` | Loading the tasks, the copy rule and the cutoff |
| `jevlin_dated_search/prompt.py` | The prompt, the answer line and the reward |
| `jevlin_dated_search/scoring.py` | The reference scorer |
| `jevlin_dated_search/dated_tools.py` | `Settings` and each episode's tools |
| `jevlin_dated_search/data/tasks.jsonl` | The 46 questions |
| `scripts/copy_tasks.py` | Writes the task file from the full task-set file |
| `tests/` | The tests, standard library only, against a fake Jevlin API |

## Tests

From the repository root, with the `jevlin` package on the path:

```
PYTHONPATH=src python -m unittest discover -s environments/jevlin_dated_search/tests -t environments/jevlin_dated_search
```

The tests make no network call: a tripwire refuses any connection, and every Jevlin call goes to a fake API that answers with placeholder pages. They cover the task file, the prompt, the answer line, the scorer, the cutoff of every call, the answer-key guard, the key, and whole episodes with a scripted model.
