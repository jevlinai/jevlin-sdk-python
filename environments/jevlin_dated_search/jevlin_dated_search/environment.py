# SPDX-License-Identifier: Apache-2.0
"""The verifiers environment: the taskset, its task and the task's reward.

`JevlinDatedSearchTaskset` yields one task per item, in file order. A task's prompt is `render_prompt(item)` as
the user message, with no system prompt; the item rides along in the task's data for the reward and the tools,
and the model sees only the prompt. The reward, `correct`, is the scorer on the final reply's `ANSWER:` line.

With `search` on (the default), each rollout gets its own tool server, `JevlinDatedSearchToolset`: `search` and
`read` dated at the item's `as_of`. With `search` off, the task is the same with no tools: the no-search baseline.
The environment brings no harness of its own: run it with the stock `null` harness.

`toolsets()` runs in the main process: when the run starts, before any rollout, and again as each rollout's server
is built. It makes `tools.key_file` absolute (with `~` expanded) against the main process's working directory and
checks the file there with `jevlin`'s own key-file rules, so a missing file, one others can read or a symlink stops
the run before any rollout starts. Each tool server then gets the absolute path: it runs in a working directory of
its own, where a relative path would point elsewhere. The path is made absolute without following links or folding
`..`, so the file checked is the file the operator named, and a key file that is a symlink is still refused.
"""
import os
import pathlib
from typing import Any

import verifiers.v1 as vf
from jevlin import KeySource

from .prompt import render_prompt, reward
from .tasks import load_tasks
from .toolset import JevlinDatedSearchState, JevlinDatedSearchToolset, JevlinDatedSearchToolsetConfig


class JevlinDatedSearchData(vf.TaskData):
    item: dict[str, Any]
    """The item as the task file has it: the question, the gold answer, the dates and the sources."""


class JevlinDatedSearchTaskConfig(vf.TaskConfig):
    """The task's options, under `--env.taskset.task.*`."""

    search: bool = True
    """Give the model the dated `search` and `read` tools. Off: the no-search baseline, with the same prompt."""
    tools: JevlinDatedSearchToolsetConfig = JevlinDatedSearchToolsetConfig()
    """The tools' options, among them the key file's path (`tools.key_file`), which search needs."""


class JevlinDatedSearchTask(
    vf.Task[JevlinDatedSearchData, JevlinDatedSearchState, JevlinDatedSearchTaskConfig]
):
    @classmethod
    def toolsets(cls, config: JevlinDatedSearchTaskConfig) -> list[vf.Toolset]:
        """One `JevlinDatedSearchToolset` per rollout with search on, none with it off. The key file's path is made
        absolute and the file checked here; a refusal is a `ConfigError` that names neither the path nor the key."""
        if not config.search:
            return []
        if config.tools.key_file is None:
            raise ValueError(
                "search needs the Jevlin key file's path: set env.taskset.task.tools.key_file "
                "(the tool server does not see JEVLIN_API_KEY)"
            )
        path = str(pathlib.Path(os.path.expanduser(config.tools.key_file)).absolute())
        KeySource.from_file(path)  # the check; the key it returns is dropped here
        return [JevlinDatedSearchToolset(config.tools.model_copy(update={"key_file": path}))]

    @vf.stop(skip_scoring=True)
    def tools_stopped(self, trace: vf.Trace) -> bool | tuple[bool, dict[str, str]]:
        """End a rollout the tools stopped before its next model call. It keeps no reward and is dropped."""
        reason = trace.state.stop_reason
        if reason is None:
            return False
        trace.drop(f"the dated tools stopped the rollout: {reason}")
        return True, {"error": reason}

    @vf.reward
    async def correct(self, task: JevlinDatedSearchData, trace: vf.Trace) -> float:
        """1.0 if the final reply's `ANSWER:` line matches the gold answer, else 0.0."""
        reason = trace.state.stop_reason
        if reason is not None:  # stopped on the last turn, so no model call ran the stop
            trace.drop(f"the dated tools stopped the rollout: {reason}")
            return 0.0
        return reward(task.item, trace.last_reply)

    @vf.metric
    async def searches(self, trace: vf.Trace) -> float:
        """Searches sent in the rollout."""
        return float(trace.state.searches)

    @vf.metric
    async def reads(self, trace: vf.Trace) -> float:
        """Page reads sent in the rollout."""
        return float(trace.state.reads)


class JevlinDatedSearchConfig(vf.TasksetConfig):
    """The taskset's options, under `--env.taskset.*`."""

    task: JevlinDatedSearchTaskConfig = JevlinDatedSearchTaskConfig()


class JevlinDatedSearchTaskset(vf.Taskset[JevlinDatedSearchTask, JevlinDatedSearchConfig]):
    """The 46 dated questions, one task each, in file order."""

    def load(self):
        for item in load_tasks():
            data = JevlinDatedSearchData(id=item["id"], name=item["id"], prompt=render_prompt(item), item=item)
            yield JevlinDatedSearchTask(data, self.config.task)
