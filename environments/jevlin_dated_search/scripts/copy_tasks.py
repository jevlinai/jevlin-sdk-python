# SPDX-License-Identifier: Apache-2.0
"""Write the environment's task file from a full task-set file.

Usage: python scripts/copy_tasks.py SOURCE [DEST]

SOURCE is a task-set file with the full source records (URL, fetch record and a short quotation for each
source). DEST defaults to the environment's `jevlin_dated_search/data/tasks.jsonl`. The copy keeps the task
fields and each source's URL, and drops the rest (see `jevlin_dated_search.tasks.public_item`).
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from jevlin_dated_search.tasks import DATA_FILE, copy_tasks  # noqa: E402  (the package next to this folder)


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print("usage: copy_tasks.py SOURCE [DEST]", file=sys.stderr)
        return 2
    dest = pathlib.Path(argv[2]) if len(argv) == 3 else DATA_FILE
    count = copy_tasks(argv[1], dest)
    print(f"copied {count} items")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
