# SPDX-License-Identifier: Apache-2.0
"""jevlin-dated-search: dated questions answered with web search limited to each question's date.

The parts here are standard library plus `jevlin`: the tasks (`tasks`), the prompt and the answer line
(`prompt`), the scorer (`scoring`) and each episode's dated search and read tools (`dated_tools`).
"""
from .dated_tools import DEFAULT_MAX_READS, DEFAULT_MAX_SEARCHES, Settings
from .prompt import parse_answer, render_prompt, reward
from .scoring import score
from .tasks import cutoff_of, load_tasks

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_MAX_READS",
    "DEFAULT_MAX_SEARCHES",
    "Settings",
    "cutoff_of",
    "load_tasks",
    "parse_answer",
    "render_prompt",
    "reward",
    "score",
]
