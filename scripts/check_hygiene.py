"""Refuse what an outside reader of this repository must not find in a committed file.

Standard library only. Usage: python scripts/check_hygiene.py [ROOT]
       python scripts/check_hygiene.py --hash NAME

It reads every file from `git ls-files` and prints `file:line: class` for each line that holds an internal host
or repository name (matched by hash, see _rules.py), a local path, an email address (except a GitHub `noreply` one in a workflow file) or a key
shape. It never prints the match. A binary file fails the check.

`--hash NAME` prints the hash to add to `NAME_HASHES` in _rules.py. Pass a name on the command line only on your
own machine, and never commit it.
"""
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _rules  # noqa: E402  (the shared refusal rules, next to this file)

ROOT = pathlib.Path(__file__).resolve().parent.parent
# files that may be binary: none today
BINARY_ALLOWED: frozenset[str] = frozenset()


def tracked_files(root: pathlib.Path) -> list[str]:
    done = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8"
    )
    return sorted(name for name in done.stdout.split("\0") if name)


def scan(root: pathlib.Path, names: list[str]) -> list[str]:
    """One `file:line: class` per finding (a file name that is itself refused is shown as `<file #n>`)."""
    findings: list[str] = []
    for n, name in enumerate(names, start=1):
        shown = f"<file #{n}>" if _rules.tree_classes(name) else name
        data = (root / name).read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            if name not in BINARY_ALLOWED:
                findings.append(f"{shown}: binary file")
            continue
        for label in _rules.tree_classes(name):
            findings.append(f"{shown}: file name: {label}")
        for number, line in enumerate(text.splitlines(), start=1):
            for label in _rules.tree_classes(line, workflow=name.startswith(".github/workflows/")):
                findings.append(f"{shown}:{number}: {label}")
    return findings


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "--hash":
        print(_rules.name_hash(argv[2]))
        return 0
    root = pathlib.Path(argv[1]) if len(argv) == 2 else ROOT
    findings = scan(root, tracked_files(root))
    for line in findings:
        print(line)
    if findings:
        print(f"check_hygiene FAILED: {len(findings)} finding(s)", file=sys.stderr)
        return 1
    print("check_hygiene ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
