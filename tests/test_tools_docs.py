"""The numbers and rules the guides state for AsyncClient and the tools are the ones in the code."""
import inspect
import pathlib
import re
import unittest

import jevlin.aio as aio
import jevlin.timeutil as timeutil
import jevlin.tools as tools
from jevlin import AsyncClient
from jevlin.client import MIN_SCRUBBED_KEY_LENGTH
from jevlin.tools import DEFAULT_ANSWER_KEY_RULES, ToolSet

DOCS = pathlib.Path(__file__).resolve().parent.parent / "docs"
TOOLS = (DOCS / "tools.md").read_text(encoding="utf-8")
ASYNC = (DOCS / "async.md").read_text(encoding="utf-8")


def _int(text: str) -> int:
    return int(text.replace(",", ""))


class ToolDocsTests(unittest.TestCase):
    def test_max_concurrency(self) -> None:
        m = re.search(r"\*\*`max_concurrency`\*\* \(an int from (\d+) to (\d+), (\d+) by default\)", ASYNC)
        assert m is not None
        default = inspect.signature(AsyncClient).parameters["max_concurrency"].default
        self.assertEqual((int(m.group(1)), int(m.group(2)), int(m.group(3))), (1, aio.MAX_CONCURRENCY, default))

    def test_budgets_and_bounds(self) -> None:
        params = inspect.signature(ToolSet).parameters
        m = re.search(r"`max_searches` \((\d+) by default\) and `max_reads` \((\d+)\), each an int from (\d+) to (\d+)", TOOLS)
        assert m is not None
        self.assertEqual(
            tuple(int(g) for g in m.groups()),
            (params["max_searches"].default, params["max_reads"].default, 0, tools._BUDGET_LIMIT),
        )
        m = re.search(r"`max_results` \((\d+); (\d+) to (\d+)\)", TOOLS)
        assert m is not None
        self.assertEqual(tuple(int(g) for g in m.groups()), (params["max_results"].default, 1, tools._RESULTS_LIMIT))
        m = re.search(r"`read_chars` \(([\d,]+); (\d+) to ([\d,]+)\) cuts a read's text; the request asks for at least ([\d,]+) characters", TOOLS)
        assert m is not None
        self.assertEqual(
            tuple(_int(g) for g in m.groups()),
            (params["read_chars"].default, 1, tools._READ_CHARS_LIMIT, tools._FETCH_MIN_CHARS),
        )

    def test_argument_limits(self) -> None:
        m = re.search(r"A query is at most ([\d,]+) bytes; a URL is one http\(s\) URL of printable ASCII, at most ([\d,]+) characters", TOOLS)
        assert m is not None
        self.assertEqual((_int(m.group(1)), _int(m.group(2))), (tools._QUERY_MAX_BYTES, tools._URL_MAX))
        m = re.search(r"appear only as `\[a-z0-9_\]`, at most (\d+) characters", TOOLS)
        assert m is not None
        self.assertEqual(len(tools._safe("x" * 100)), int(m.group(1)))

    def test_the_key_redaction_numbers(self) -> None:
        m = re.search(r"for a key with at least (\d+) ASCII letters and digits", TOOLS)
        assert m is not None
        self.assertEqual(int(m.group(1)), MIN_SCRUBBED_KEY_LENGTH)
        m = re.search(r"at most (\d+) times, and becomes `<redacted>` whole when the last of those reads still finds", TOOLS)
        assert m is not None
        self.assertEqual(int(m.group(1)), tools._KEY_ROUNDS)
        m = re.search(r"that part is replaced too once it holds (\d+) or more of the key's letters and digits", TOOLS)
        assert m is not None
        self.assertEqual(int(m.group(1)), tools._CUT_PART_MIN)

    def test_the_cutoff_and_guard_numbers(self) -> None:
        m = re.search(r"A time with more than (\d+) fraction digits is cut to (\d+), .*? dropped from (\d+) microseconds before T", TOOLS)
        assert m is not None
        self.assertEqual((int(m.group(1)), int(m.group(2)), int(m.group(3))), (6, 6, timeutil.OVER_PRECISE_US))
        m = re.search(r"More than (\d+) wrapped URLs in one URL are excluded", TOOLS)
        assert m is not None
        self.assertEqual(int(m.group(1)), tools._EMBEDDED_MAX)
        m = re.search(r"a host over (\d+) characters", TOOLS)
        assert m is not None
        self.assertEqual(int(m.group(1)), tools._HOST_MAX)

    def test_the_rules_table_is_the_default_rules(self) -> None:
        section = TOOLS[TOOLS.index("## Answer-key sources") :]
        rows = re.findall(r"^\| `([^`]+)` \| (`[^`]*`|\(any\)) \|$", section, re.MULTILINE)
        stated = tuple((host, "" if prefix == "(any)" else prefix.strip("`")) for host, prefix in rows)
        self.assertEqual(stated, DEFAULT_ANSWER_KEY_RULES)

    def test_the_mode_message(self) -> None:
        self.assertIn('("a ToolSet is dated (a pinned client or as_of) or explicitly live=True")', TOOLS)

    def test_the_cancellation_note(self) -> None:
        self.assertIn("**A cancelled call may still be charged.**", ASYNC)
        self.assertIn("A cancelled call may still be charged", " ".join((aio.__doc__ or "").split()))
        self.assertIn("A cancelled call may still be charged", " ".join((AsyncClient.__doc__ or "").split()))
        self.assertIn("**not a security boundary**", TOOLS)
        self.assertIn("**opt-in**", TOOLS)


if __name__ == "__main__":
    unittest.main()
