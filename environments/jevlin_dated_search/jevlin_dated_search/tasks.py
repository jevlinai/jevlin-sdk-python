# SPDX-License-Identifier: Apache-2.0
"""The task set: 46 dated questions, one JSON object per line in `data/tasks.jsonl`.

`load_tasks()` reads the shipped file. `public_item(item)` is the copy rule that made it from the full task set:
it keeps the task fields and each source's URL, and drops everything else (the quotations from source pages and
the fetch records), so no page text ships. `scripts/copy_tasks.py` applies it to a full task-set file.
"""

import datetime as dt
import json
import os
import pathlib
from collections.abc import Iterable, Mapping
from typing import Any

DATA_FILE = pathlib.Path(__file__).resolve().parent / "data" / "tasks.jsonl"

# the fields kept, in the order they are written; `choices` and `tolerance` only where the item has them
KEPT_FIELDS = (
    "id",
    "question",
    "answer_type",
    "choices",
    "gold",
    "tolerance",
    "category",
    "as_of",
    "event_date",
    "resolution_date",
    "unknowable_because",
    "sources",
)
OPTIONAL_FIELDS = frozenset({"choices", "tolerance"})
SOURCE_FIELDS = ("url",)

Item = dict[str, Any]


def public_item(item: Mapping[str, Any]) -> Item:
    """The item as it ships: the kept fields in `KEPT_FIELDS` order and each source reduced to its URL.

    Raises ValueError for an item that is not marked verified, lacks a required field or has a source with no
    https URL: the copy never guesses."""
    if item.get("verified") is not True:
        raise ValueError(f"{item.get('id', '<no id>')}: only verified items are copied")
    return kept_fields(item)


def kept_fields(item: Mapping[str, Any]) -> Item:
    """The kept fields of `item` in `KEPT_FIELDS` order, each source reduced to its URL (see `public_item`)."""
    out: Item = {}
    for field in KEPT_FIELDS:
        if field not in item:
            if field in OPTIONAL_FIELDS:
                continue
            raise ValueError(f"{item.get('id', '<no id>')}: missing field {field!r}")
        out[field] = item[field]
    sources = out["sources"]
    if not isinstance(sources, list) or not sources:
        raise ValueError(f"{out['id']}: sources must be a non-empty list")
    kept_sources = []
    for source in sources:
        url = source.get("url") if isinstance(source, Mapping) else None
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError(f"{out['id']}: each source needs an https URL")
        kept_sources.append({"url": url})
    out["sources"] = kept_sources
    return out


def dump_line(item: Mapping[str, Any]) -> str:
    """One line of the task file: the item as JSON, non-ASCII kept as is, and a newline."""
    return json.dumps(item, ensure_ascii=False) + "\n"


def render_file(items: Iterable[Mapping[str, Any]]) -> str:
    """The task file's text for these source items."""
    return "".join(dump_line(public_item(item)) for item in items)


def read_jsonl(path: str | os.PathLike[str]) -> list[Item]:
    """Every non-blank line of a JSON Lines file, each a JSON object."""
    items: list[Item] = []
    with open(path, encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"line {number}: not a JSON object")
            items.append(value)
    return items


def copy_tasks(source: str | os.PathLike[str], dest: str | os.PathLike[str] = DATA_FILE) -> int:
    """Write the public copy of the task-set file `source` to `dest`; returns the number of items."""
    items = read_jsonl(source)
    text = render_file(items)
    with open(dest, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return len(items)


def load_tasks(path: str | os.PathLike[str] = DATA_FILE) -> list[Item]:
    """The tasks in `path` (the shipped file by default), in file order."""
    return read_jsonl(path)


def cutoff_of(item: Mapping[str, Any]) -> str:
    """The search cutoff for an item: the start of its `as_of` day in UTC, as `YYYY-MM-DDT00:00:00Z`."""
    as_of = item["as_of"]
    if not isinstance(as_of, str):
        raise ValueError("as_of must be a YYYY-MM-DD string")
    day = dt.date.fromisoformat(as_of)
    if day.isoformat() != as_of:
        raise ValueError("as_of must be a YYYY-MM-DD string")
    return f"{as_of}T00:00:00Z"
