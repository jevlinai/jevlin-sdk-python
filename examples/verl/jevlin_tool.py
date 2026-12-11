# /// script
# requires-python = ">=3.11"
# dependencies = ["jevlin>=0.2.0", "verl==0.10.0"]
# ///
"""veRL tools for dated web search: `search` and `read`, over `jevlin.tools.AsyncToolSet`.

Requires veRL 0.10.0 (`verl.tools.base_tool.BaseTool`) and `jevlin>=0.2.0`. veRL builds one tool object per tool and
calls `create`, `execute` and `release` for every call, so a rollout's counters are kept here by the rollout's
`request_id`, which veRL passes to `execute` as `agent_data`. Nothing releases them when a rollout ends; the table is
capped, and the oldest rollout's counters go first.

The cutoff is the operator's: the `JEVLIN_AS_OF` variable, read when veRL builds the tools. Keys: `JEVLIN_API_KEY`
or `JEVLIN_KEY_FILE` (a path). No tool argument can move the cutoff.
"""
import os
import sys
from collections import OrderedDict
from typing import Any

from jevlin import AsyncClient, KeySource, SnapshotGuardError
from jevlin.tools import AsyncToolSet
from verl.tools.base_tool import BaseTool
from verl.tools.schemas import ToolResponse

MAX_ROLLOUTS = 4096
_sets: "OrderedDict[str, AsyncToolSet]" = OrderedDict()
_client: AsyncClient | None = None


def _shared_client() -> AsyncClient:
    global _client
    if _client is None:
        path = os.environ.get("JEVLIN_KEY_FILE")
        _client = AsyncClient(key=KeySource.from_file(path)) if path else AsyncClient()
    return _client


def _tools_for(rollout: str) -> AsyncToolSet:
    if rollout not in _sets:
        _sets[rollout] = AsyncToolSet(_shared_client(), as_of=os.environ["JEVLIN_AS_OF"])
        while len(_sets) > MAX_ROLLOUTS:
            _sets.popitem(last=False)
    return _sets[rollout]


class _JevlinTool(BaseTool):
    tool_name = ""

    def __init__(self, config: dict, tool_schema: Any) -> None:
        super().__init__(config, tool_schema)
        _shared_client()  # a missing key stops the run here, not mid-rollout
        if not os.environ.get("JEVLIN_AS_OF"):
            raise RuntimeError("set JEVLIN_AS_OF: the operator picks the cutoff")

    async def execute(self, instance_id: str, parameters: dict[str, Any], **kwargs: Any) -> tuple[ToolResponse, float, dict[str, float]]:
        rollout = str(getattr(kwargs.get("agent_data"), "request_id", instance_id))
        metrics: dict[str, float] = {}
        try:
            text = await _tools_for(rollout).call(self.tool_name, parameters)
        except Exception as exc:  # veRL would pass the exception's text to the model; pass only a fixed line
            print(f"jevlin tool stopped: {type(exc).__name__}", file=sys.stderr)
            text = '{"status": "error", "error": "tool unavailable"}'
            if isinstance(exc, SnapshotGuardError):
                metrics["jevlin_guard_stop"] = 1.0  # a possible leak: discard rollouts that carry this metric
        return ToolResponse(text=text), 0.0, metrics


class JevlinSearchTool(_JevlinTool):
    tool_name = "search"


class JevlinReadTool(_JevlinTool):
    tool_name = "read"
