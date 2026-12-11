# SPDX-License-Identifier: Apache-2.0
"""Each episode's tools: `search(query)` and `read(url)` from `jevlin.tools.ToolSet`, dated at the item's cutoff.

The cutoff is the start of the item's `as_of` day in UTC (`tasks.cutoff_of`). It comes from the item, never from
the model: no tool takes a date, and the tool layer refuses any argument outside its schema. A dated search also
drops a result published after the cutoff.

`Settings` holds the options. With `search=False` an episode gets no tools at all: the no-search baseline, with
the same prompt. The answer-key guard is on by default: a search result on a benchmark or dataset host (GitHub,
Hugging Face datasets, Kaggle and the like) is dropped, and a read of one is refused unsent.

The key is read from `key_file` (a file only its owner can read) or, without one, from `JEVLIN_API_KEY`. It is
held in the client's `Secret` only: `Settings` keeps the file's path, never the key.
"""
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from jevlin import Client, KeySource, Transport
from jevlin.tools import AnswerKeyGuard, ToolSet

from .tasks import cutoff_of

DEFAULT_MAX_SEARCHES = 4
DEFAULT_MAX_READS = 2


@dataclass(frozen=True)
class Settings:
    """The environment's options. `max_searches` and `max_reads` are per episode, from 0 to 100."""

    search: bool = True
    max_searches: int = DEFAULT_MAX_SEARCHES
    max_reads: int = DEFAULT_MAX_READS
    answer_key_guard: bool = True
    key_file: str | None = None

    def __post_init__(self) -> None:
        for name in ("search", "answer_key_guard"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a bool")
        for name in ("max_searches", "max_reads"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
                raise ValueError(f"{name} must be an int from 0 to 100")
        if self.key_file is not None and not isinstance(self.key_file, (str, os.PathLike)):
            raise ValueError("key_file must be a path or None")

    def client(self, transport: Transport | None = None) -> Client:
        """A client with the key from `key_file`, or from `JEVLIN_API_KEY` without one. `transport` replaces the
        HTTP stack (the tests pass a fake one)."""
        key = KeySource.from_file(self.key_file) if self.key_file is not None else KeySource.from_env()
        return Client(key=key, transport=transport)

    def tools(self, item: Mapping[str, Any], client: Client) -> ToolSet | None:
        """One episode's tools for `item`, or None for the no-search baseline. Build one per episode: the tool set
        holds the episode's call counts."""
        if not self.search:
            return None
        return ToolSet(
            client,
            as_of=cutoff_of(item),
            max_searches=self.max_searches,
            max_reads=self.max_reads,
            guard=AnswerKeyGuard() if self.answer_key_guard else None,
        )
