# /// script
# requires-python = ">=3.11"
# dependencies = ["jevlin>=0.2.0", "trl==1.20.0", "transformers>=5.2.0", "datasets"]
# ///
"""The setup for TRL's GRPO trainer with dated web search as tools. It is not a training recipe.

TRL builds the model's tool schemas from public method signatures and Google-style docstrings. A plain `tools=[...]`
list would share one tool set (and its search and read budgets) across every rollout, so this uses TRL's
`environment_factory` (marked experimental in TRL), which makes one environment per rollout and calls `reset()`
before each. `reset()` builds a fresh `AsyncToolSet`, so each rollout has its own counters.

The cutoff is the operator's: the `JEVLIN_AS_OF` variable, never a tool argument. Keys: `JEVLIN_API_KEY`, or
`JEVLIN_KEY_FILE` (a path). The dataset and the reward below are placeholders.

    JEVLIN_AS_OF=2026-03-01T00:00:00Z python trl_grpo_tools.py
"""
import os
import sys

from jevlin import AsyncClient, KeySource, SnapshotGuardError
from jevlin.tools import AsyncToolSet


class DatedSearch:
    """One rollout's environment. Its public methods, except `reset`, are the model's tools."""

    def __init__(self) -> None:
        path = os.environ.get("JEVLIN_KEY_FILE")
        self._client = AsyncClient(key=KeySource.from_file(path)) if path else AsyncClient()
        self._as_of = os.environ["JEVLIN_AS_OF"]  # the operator's cutoff; a missing one stops the run
        self._tools = AsyncToolSet(self._client, as_of=self._as_of)
        self.guard_stopped = False

    def reset(self, **dataset_columns: object) -> None:
        self._tools = AsyncToolSet(self._client, as_of=self._as_of)  # fresh counters for the new rollout
        self.guard_stopped = False

    async def _call(self, name: str, arguments: dict[str, str]) -> str:
        # TRL puts str(exception) into the tool result the model reads, so no exception may leave a tool method.
        try:
            return await self._tools.call(name, arguments)
        except Exception as exc:
            print(f"jevlin tool stopped: {type(exc).__name__}", file=sys.stderr, flush=True)
            if isinstance(exc, SnapshotGuardError):
                self.guard_stopped = True  # a possible leak: a real reward must discard this rollout
            return '{"status": "error", "error": "tool unavailable"}'

    async def search(self, query: str) -> str:
        """Search the web for pages published before the run's cutoff.

        Args:
            query: What to search for.

        Returns:
            A JSON object with a list of results, each with a ref, title, url, snippet and date.
        """
        return await self._call("search", {"query": query})

    async def read(self, url: str) -> str:
        """Read a page that an earlier search returned.

        Args:
            url: The address of a page from a search result.

        Returns:
            A JSON object with the page's title and text.
        """
        return await self._call("read", {"url": url})


def reward_stub(completions: list[object], environments: list[DatedSearch], **kwargs: object) -> list[float | None]:
    """Placeholder: a real reward scores each completion against the task's answer (a dataset column).

    None drops the sample from this reward: keep that for a rollout whose guard stopped it (`guard_stopped`)."""
    return [None if env.guard_stopped else 0.0 for env in environments]


def build_trainer(output_dir: str = "grpo-dated-search"):  # type: ignore[no-untyped-def]
    from datasets import Dataset
    from trl import GRPOConfig, GRPOTrainer

    rows = [{"prompt": [{"role": "user", "content": "Placeholder question: what was announced in March?"}]}] * 8
    return GRPOTrainer(
        model="Qwen/Qwen3-0.6B",  # any model whose chat template supports tool calling
        reward_funcs=reward_stub,
        args=GRPOConfig(output_dir=output_dir, max_tool_calling_iterations=4),
        train_dataset=Dataset.from_list(rows),
        environment_factory=DatedSearch,
    )


if __name__ == "__main__":
    build_trainer().train()
