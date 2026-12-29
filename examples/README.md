# Examples

Short files that give an agent or RL framework dated web search as a tool, on top of `jevlin.tools` (`ToolSet` and `AsyncToolSet`, in jevlin 0.2.0 or later). They are not part of the installed package, and the tests check the structure of the framework examples only (see `tests/test_examples.py`). `mcp_server.py` has been run once by hand against the live service, with an MCP client calling both tools (2026-12-23). The OpenAI, TRL and veRL examples have not been run against a live API or a live trainer. Each file starts with an inline script header (PEP 723) that pins its framework, so `uv run examples/openai_tools.py` can resolve it; read the file before you run it.

In every framework example the operator sets the cutoff (a flag or the `JEVLIN_AS_OF` variable); no tool takes a date, a cutoff or a provider from the model. Keys come from `JEVLIN_API_KEY` or a key file named by `JEVLIN_KEY_FILE`, and are never printed.

- **`openai_tools.py`** (`openai==3.66.0`): a chat-completions tool loop. The tool definitions are the tool set's `definitions("openai")`, each call goes through `ToolSet.call`, and the loop stops after `--max-turns`. It does not stream, and it has no retry for the model API.
- **`mcp_server.py`** (`mcp==2.3.0`): a stdio MCP server with `search` and `read`, on the SDK's low-level `Server` so the tool list is exactly `AsyncToolSet.definitions("mcp")`. One tool set serves the whole process, so the budgets are for the whole server run, not per conversation. It does not do HTTP transports or authentication.
- **`trl_grpo_tools.py`** (`trl==1.20.0`): the setup for TRL's GRPO trainer with the tools, using `environment_factory` so each rollout has its own tool set and counters. TRL marks that argument experimental. The dataset is eight copies of a placeholder question and the reward is a stub that says where a real one goes: this is the setup only, not a training recipe. It needs a model whose chat template supports tool calling.
- **`verl/`** (`verl==0.10.0`): `jevlin_tool.py` (two veRL tool classes), `tool_config.yaml` (generated from the tool layer's schemas) and a README with the run flag. It does no reward shaping.

## Check answers your agent already gets right

**[`audit_answers/`](audit_answers/README.md)** is a different kind of example: a small scorer for an agent's saved answers. It checks the outcome and each credit ("who said so") apart, against the evidence the agent was shown, and compares two prompts on the same evidence. The scorer and its invented data run offline on Python 3.9 or later, with no package and no key. One optional file records the searches with this client. It has its own tests, which `tests/test_examples.py` runs.

## When the tool layer raises

The tool layer answers what the model sent (a wrong argument, a spent budget, an unknown tool) with an observation. It raises for what the operator or the service did: a cutoff-guard refusal (`SnapshotGuardError`), a refused key, a run budget. That text must never reach the model, and a guard refusal means a page may have been served from after the cutoff.

- `openai_tools.py`: the exception propagates and the script stops.
- `mcp_server.py`: the server prints the exception's type to stderr and exits with code 2; the client sees the server stop, never the text.
- `trl_grpo_tools.py`: TRL (1.20.0) would put `str(exception)` into the tool result, so the tool methods catch it, print only the type to stderr and return `{"status": "error", "error": "tool unavailable"}`. After a `SnapshotGuardError` the environment's `guard_stopped` is true; the reward stub returns `None` for such a rollout, and a real reward must discard it.
- `verl/`: the same fixed JSON text; after a `SnapshotGuardError` the call's metrics hold `jevlin_guard_stop: 1.0`, and rollouts that carry it must be discarded.

## Other frameworks

There is no code here for these. Each has its own way to call Python tools or to start an MCP server, which we have not verified or tested.

- **ART**, **rLLM**, **SkyRL** and **Agent Lightning**: if your rollout code can call a Python function as a tool, follow `openai_tools.py`: build one `ToolSet` per rollout and pass the model's tool name and arguments to `ToolSet.call`. Use the `AsyncToolSet` when your rollouts run on an event loop, as `trl_grpo_tools.py` does.
- **Tinker**: you drive it from your own Python code, so the same applies there: follow `openai_tools.py`.
- If a framework can attach an MCP server instead, `mcp_server.py` serves the same two tools. Mind the shared budgets noted above.
