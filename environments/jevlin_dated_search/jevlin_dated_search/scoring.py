# SPDX-License-Identifier: Apache-2.0
"""The task set's scorer: `score(item, answer)` is 1.0 when `answer` matches the item's gold, else 0.0.

Standard library only. The functions below are the task set's own reference scorer, unchanged: the README's
"Scoring" section describes the rules for each answer type.
"""

import math
import re
import unicodedata

ANSWER_TYPES = ("yes_no", "choice", "number", "year")

YES_WORDS = frozenset({"yes", "y", "true"})
NO_WORDS = frozenset({"no", "n", "false"})

# Digits with thousands separators (",", thin space, narrow no-break space) or a plain number.
_NUMBER_RE = re.compile(r"[-+−]?(?:\d{1,3}(?:[,  ]\d{3})+|\d+)(?:\.\d+)?|[-+−]?\.\d+")
_YEAR_TOKEN_RE = re.compile(r"(?<![\d.,])\d{4}(?![\d.,]*\d)")
_APOSTROPHES = "'‘’ʼ`"


# --------------------------------------------------------------------------- scoring

def normalize(text):
    """Lower-case, fold accents, drop apostrophes, turn other punctuation into
    spaces and collapse whitespace."""
    text = unicodedata.normalize("NFKD", str(text))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold()
    out = []
    for ch in text:
        if ch in _APOSTROPHES:
            continue
        cat = unicodedata.category(ch)
        if cat.startswith("P") or cat.startswith("S"):
            out.append(" ")
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def parse_yes_no(answer):
    """Return "yes", "no" or None for an answer string (or bool)."""
    if isinstance(answer, bool):
        return "yes" if answer else "no"
    norm = normalize(answer)
    if norm in YES_WORDS:
        return "yes"
    if norm in NO_WORDS:
        return "no"
    return None


def parse_number(answer):
    """Return the single number in an answer, or None if there is none or more than one.

    Accepts plain numbers and strings such as "3.75%", "316 seats" or "406,771 km".
    """
    if isinstance(answer, bool):
        return None
    if isinstance(answer, (int, float)):
        return float(answer) if math.isfinite(answer) else None
    tokens = _NUMBER_RE.findall(str(answer))
    if len(tokens) != 1:
        return None
    token = tokens[0].replace(",", "").replace(" ", "").replace(" ", "").replace("−", "-")
    try:
        value = float(token)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse_year(answer):
    """Return the single four-digit year in an answer, or None."""
    if isinstance(answer, bool):
        return None
    if isinstance(answer, int):
        return answer
    if isinstance(answer, float):
        return int(answer) if answer.is_integer() else None
    tokens = _YEAR_TOKEN_RE.findall(str(answer))
    if len(tokens) != 1:
        return None
    return int(tokens[0])


def within_tolerance(value, gold, tolerance):
    tolerance = tolerance or {"abs": 0}
    if "abs" in tolerance:
        allowed = float(tolerance["abs"])
    else:
        allowed = float(tolerance["rel"]) * abs(float(gold))
    # A tiny epsilon so that e.g. 3.0 vs 3.05 with abs 0.05 is not lost to float error.
    return abs(value - float(gold)) <= allowed + 1e-9 * max(1.0, abs(float(gold)))


def is_correct(item, answer):
    """True when ``answer`` matches the item's gold under the rules for its answer_type."""
    if answer is None:
        return False
    kind = item["answer_type"]
    gold = item["gold"]
    if kind == "yes_no":
        return parse_yes_no(answer) == gold
    if kind == "choice":
        return normalize(answer) == normalize(gold)
    if kind == "number":
        value = parse_number(answer)
        return value is not None and within_tolerance(value, gold, item.get("tolerance"))
    if kind == "year":
        return parse_year(answer) == int(gold)
    raise ValueError("unknown answer_type: %r" % (kind,))


def score(item, answer):
    """1.0 for a correct answer, 0.0 otherwise."""
    return 1.0 if is_correct(item, answer) else 0.0
