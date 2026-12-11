# SPDX-License-Identifier: Apache-2.0
"""What the policy sees, and how its answer is read.

`render_prompt(item)` uses only the question, the choices (for a choice item), the `as_of` date and the answer
format for the item's type. The gold, the sources, the event and resolution dates and the reason the answer was
unknowable never reach it. The prompt is the same with and without search tools.

The answer is the last line of the final reply that starts with `ANSWER:` (any letter case, after leading
white space), with the text after the prefix stripped. A reply with no such line has no answer and scores 0.0.
"""
from collections.abc import Mapping
from typing import Any

from .scoring import score

ANSWER_PREFIX = "ANSWER:"

FORMATS = {
    "yes_no": "Answer yes or no.",
    "choice": "Answer with one of the choices, written as it appears in the list.",
    "number": "Answer with a single number. A unit or a percent sign may follow it.",
    "year": "Answer with a single four-digit year.",
}


def render_prompt(item: Mapping[str, Any]) -> str:
    """The user prompt for one item."""
    kind = item["answer_type"]
    if kind not in FORMATS:
        raise ValueError(f"unknown answer_type: {kind!r}")
    parts = [
        f"Today's date is {item['as_of']}. Answer the question below as of that date.",
        f"Question: {item['question']}",
    ]
    if kind == "choice":
        parts.append("Choices:\n" + "\n".join(f"- {choice}" for choice in item["choices"]))
    parts.append(
        f"{FORMATS[kind]} If you are not sure, give your best answer.\n"
        f"End your reply with one line of the form {ANSWER_PREFIX} <your answer>"
    )
    return "\n\n".join(parts)


def parse_answer(text: object) -> str | None:
    """The answer in a final reply: the text after `ANSWER:` on the last line that starts with it, stripped; None
    when no line does (or `text` is not a string)."""
    if not isinstance(text, str):
        return None
    found = None
    size = len(ANSWER_PREFIX)
    for line in text.splitlines():
        stripped = line.strip()
        head = stripped[:size]
        if head.isascii() and head.upper() == ANSWER_PREFIX:
            found = stripped[size:].strip()
    return found


def reward(item: Mapping[str, Any], final_reply: object) -> float:
    """1.0 when the answer in `final_reply` matches the item's gold, else 0.0 (no answer line is 0.0)."""
    return score(item, parse_answer(final_reply))
