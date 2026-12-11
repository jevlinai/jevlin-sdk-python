# SPDX-License-Identifier: Apache-2.0
"""jevlin-dated-search: dated questions answered with web search limited to each question's date.

The standard-library parts, with `jevlin`: the tasks (`tasks`), the prompt and the answer line (`prompt`), the
scorer (`scoring`) and each episode's dated search and read tools (`dated_tools`).

The verifiers environment (`environment`, `toolset`) loads on first use, so the parts above import without
verifiers. `JevlinDatedSearchTaskset` is the one taskset this package exports, as verifiers' loader requires:
`vf-run jevlin-dated-search` and `vf.load_environment` find it by the package's name.
"""
import importlib

from .dated_tools import DEFAULT_MAX_READS, DEFAULT_MAX_SEARCHES, Settings
from .prompt import parse_answer, render_prompt, reward
from .scoring import score
from .tasks import cutoff_of, load_tasks

__version__ = "0.1.0"

_VERIFIERS = {
    "JevlinDatedSearchTaskset": "environment",
    "JevlinDatedSearchTask": "environment",
    "JevlinDatedSearchConfig": "environment",
    "JevlinDatedSearchTaskConfig": "environment",
    "JevlinDatedSearchData": "environment",
    "JevlinDatedSearchToolset": "toolset",
    "JevlinDatedSearchToolsetConfig": "toolset",
    "JevlinDatedSearchState": "toolset",
}

__all__ = [
    "DEFAULT_MAX_READS",
    "DEFAULT_MAX_SEARCHES",
    "JevlinDatedSearchTaskset",
    "Settings",
    "cutoff_of",
    "load_tasks",
    "parse_answer",
    "render_prompt",
    "reward",
    "score",
]


def __getattr__(name: str) -> object:
    module = _VERIFIERS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value
