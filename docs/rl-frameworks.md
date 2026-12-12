# RL frameworks

The tool layer, [Tools for agents and RL](tools.md), is what a framework calls: one `ToolSet` or `AsyncToolSet` per episode, its definitions in the OpenAI, Anthropic or MCP style, and one JSON observation per tool call. Two parts of this repository build on it.

## Examples

Short examples for agent and RL frameworks (OpenAI tool calls, MCP, TRL, veRL) are in [`examples/`](../examples/README.md); they are not installed with the package. The [examples README](../examples/README.md) says what each one does and leaves out, what each does when the tool layer raises, and how to follow them in a framework that has no example here.

## An environment of dated questions

To train or evaluate an agent on dated questions, see [`environments/jevlin_dated_search`](../environments/jevlin_dated_search/README.md): 46 questions, each answered with search and reads limited to its own date. It is a separate project and is not part of the `jevlin` package.

## Wiring it into your own trainer

- **One tool set per rollout.** It holds that rollout's budgets and counters; the rollouts can share one client.
- **The cutoff comes from you.** Give the tool set an `as_of`, or a client pinned to a run key's cutoff ([Run keys](run-keys.md)); no tool takes a date from the model.
- **Rollouts on an event loop** use `AsyncToolSet` over an `AsyncClient` ([Async](async.md)).
- **Caps and tags for the run** come from `jevlin.rl` ([Limits for a run](run-keys.md#limits-for-a-run-jevlinrl)).
- **Stop on what raises.** "What the model sees and what raises" in [Tools for agents and RL](tools.md) lists what a tool call raises to you. After a `SnapshotGuardError`, drop the rollout: a page from after the cutoff may have been served.
