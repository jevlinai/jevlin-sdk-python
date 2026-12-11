# SPDX-License-Identifier: Apache-2.0
"""The verifiers tool server: `search(query)` and `read(url)` over one `jevlin.tools.ToolSet` per rollout.

verifiers starts this module in a process of its own for each rollout (`python -m jevlin_dated_search.toolset`),
with the server's config as JSON. That config holds the key file's path, never the key. The process does not get
any environment variable whose name contains `API_KEY`, so `JEVLIN_API_KEY` is not seen here: the key is read from
`key_file` in `setup_task`, which also dates the tools at the rollout's item. The cutoff is the start of the item's
`as_of` day in UTC, and no tool takes a date.

A tool call returns the tool layer's JSON observation. What the tool layer raises to the operator (a refused key,
a result from a day after the cutoff, a configuration error, anything unexpected) stops the rollout instead: the
model gets `episode stopped` and never the error's text, the error's class name goes into the rollout's state,
and the task's `tools_stopped` stop ends the rollout before the next model call, unscored and dropped.
"""
import asyncio
import json

import verifiers.v1 as vf
from jevlin import Client, Transport
from jevlin.tools import ToolSet
from pydantic import Field

from .dated_tools import DEFAULT_MAX_READS, DEFAULT_MAX_SEARCHES, Settings

STOPPED = json.dumps({"status": "error", "error": "episode stopped"}, separators=(",", ":"))


class JevlinDatedSearchState(vf.State):
    """The rollout's shared state: counts and a class name, never a key, a query or page text."""

    searches: int = 0
    """Searches sent so far."""
    reads: int = 0
    """Page reads sent so far."""
    stop_reason: str | None = None
    """The class name of the error that stopped the rollout, once the tools stopped it."""


class JevlinDatedSearchToolsetConfig(vf.ToolsetConfig):
    """The tools' options, under `--env.taskset.task.tools.*`."""

    key_file: str | None = None
    """Path of the Jevlin key file: the key alone, in a file only its owner can read. Required with search on."""
    max_searches: int = Field(DEFAULT_MAX_SEARCHES, ge=0, le=100)
    """Searches per rollout."""
    max_reads: int = Field(DEFAULT_MAX_READS, ge=0, le=100)
    """Page reads per rollout."""
    answer_key_guard: bool = True
    """Drop search results on benchmark and dataset hosts, and refuse reads of them unsent."""


class JevlinDatedSearchToolset(vf.Toolset[JevlinDatedSearchToolsetConfig, JevlinDatedSearchState]):
    """One rollout's dated `search` and `read` tools."""

    TOOL_PREFIX = None  # the model sees `search` and `read`, unprefixed

    transport: Transport | None = None
    """Replaces the client's HTTP stack when set (the tests set a fake one)."""

    _tools: ToolSet | None = None

    def settings(self) -> Settings:
        c = self.config
        return Settings(
            search=True,
            max_searches=c.max_searches,
            max_reads=c.max_reads,
            answer_key_guard=c.answer_key_guard,
            key_file=c.key_file,
        )

    def client(self, settings: Settings) -> Client:
        """The rollout's client, with the key from `key_file`."""
        if settings.key_file is None:
            raise ValueError("set the key file's path in the toolset config (key_file)")
        return settings.client(transport=self.transport)

    async def setup_task(self, task) -> None:
        """Build this rollout's tools for the task's item, dated at its `as_of`."""
        settings = self.settings()
        self._tools = settings.tools(task.item, self.client(settings))

    async def _call(self, name: str, arguments: dict[str, str]) -> str:
        state = self.state
        if state.stop_reason is not None:
            return STOPPED
        try:
            if self._tools is None:
                raise RuntimeError("the tools were not set up for this rollout")
            observation = await asyncio.to_thread(self._tools.call, name, arguments)
        except Exception as exc:  # the operator's errors: stop the rollout, show the model nothing of them
            state.stop_reason = type(exc).__name__
            return STOPPED
        stats = self._tools.stats()
        state.searches, state.reads = stats.searches, stats.reads
        return observation

    @vf.tool
    async def search(self, query: str) -> str:
        """Search the web. Returns up to 10 results with a title, URL, snippet and date."""
        return await self._call("search", {"query": query})

    @vf.tool
    async def read(self, url: str) -> str:
        """Read one web page by its URL, from a search result."""
        return await self._call("read", {"url": url})


if __name__ == "__main__":
    JevlinDatedSearchToolset.run()
