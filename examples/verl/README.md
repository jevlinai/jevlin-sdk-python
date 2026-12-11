# veRL: dated search tools

`jevlin_tool.py` holds two veRL tool classes, `JevlinSearchTool` and `JevlinReadTool`, over `jevlin.tools.AsyncToolSet`. `tool_config.yaml` is the veRL tool config for them. It is written by `gen_tool_config.py` from the tool layer's own schemas (run `python gen_tool_config.py` to rewrite it), and a test checks that the committed file is what the generator writes.

Pinned: veRL 0.10.0 (`verl.tools.base_tool.BaseTool`), `jevlin>=0.2.0`.

Run flag: set the multi-turn rollout's tool config to this file and put this folder on `PYTHONPATH`, so veRL can import `jevlin_tool`:

```
PYTHONPATH=examples/verl JEVLIN_AS_OF=2026-03-01T00:00:00Z \
  python -m verl.trainer.main_ppo ... \
  actor_rollout_ref.rollout.multi_turn.enable=True \
  actor_rollout_ref.rollout.multi_turn.tool_config_path=examples/verl/tool_config.yaml
```

(`...` is your own trainer, model and data settings. Multi-turn rollout needs a rollout engine that veRL supports for it.)

- The cutoff is the `JEVLIN_AS_OF` variable, read when veRL builds the tools, so set it where the rollout workers start. No tool argument can set it.
- The key is `JEVLIN_API_KEY`, or `JEVLIN_KEY_FILE`, a path to a key file.
- veRL reads the property types and names from `tool_schema` and ignores the JSON Schema keywords it has no field for (`minLength`, `additionalProperties`). The tool layer still enforces them.
- Counters (the search and read budgets) are kept per rollout by veRL's `request_id`, in a table capped at 4096 rollouts.
- If a tool call raises, the model sees only `{"status": "error", "error": "tool unavailable"}`; the exception's class name goes to stderr. After a `SnapshotGuardError` (a possible leak) the call's metrics hold `jevlin_guard_stop: 1.0`: discard rollouts that carry it.
- Not covered: rewards (every tool call scores 0.0), and any live run.
