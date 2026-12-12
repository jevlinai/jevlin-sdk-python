"""The cutoff guard refuses a `published` text that starts with a date followed by a time or an offset with a field out
of range, or by more digits. The day check counts a date followed by text it cannot read as the next day at the
latest, which holds only for a time and an offset in range: `2026-02-28T48:00` is 2 March.

Every expected outcome is written out by hand, at a noon cutoff on 1 March 2026.
"""
import datetime as dt
import time
import unittest
from collections.abc import Callable

import jevlin.guard as guard
import jevlin.tools as tools
from jevlin import SnapshotGuardError
from tests.fakes import FakeSleep, FakeTransport, candidate, citation, make_client, merged_entry, ok, search_body
from tests.tool_fixtures import NOON, entry, fetch_reply, page, search_reply, sync_client

URL = "https://example.com/a"
NOON_AT = dt.datetime(2026, 3, 1, 12, tzinfo=dt.timezone.utc)
ACCEPTED = "accepted"
OUT_OF_RANGE = "stopped: a result's published text holds a date with a time, offset or digits out of range"
MAY_BE_AFTER = "stopped: a result's published text may be after the cutoff's UTC day"
LATER_DATE = "stopped: a result's published text starts with a date after the cutoff's UTC day"
PUBLISHED_AFTER = "stopped: a result is published after the cutoff's UTC day"
CONTRADICTS = "stopped: a result's date_evidence contradicts its published date"

# (published, outcome) at a noon cutoff on 1 March, for a citation, a merged entry and a read page
ROWS: list[tuple[str, str]] = [
    # each was read as on 1 March at the latest, though it may be later
    ("2026-02-28T48:00", OUT_OF_RANGE),  # 2 March
    ("2026-02-28T23:59-24:01", OUT_OF_RANGE),  # 2 March
    ("2026-0315", OUT_OF_RANGE),  # 31 January followed by a 5, or 15 March
    # an hour up to 23, or 24:00 with zero minutes, seconds and fraction: the start of the next day
    ("2026-02-28T23:59", ACCEPTED),
    ("2026-02-28T24:00", ACCEPTED),  # 1 March 00:00, the cutoff's day
    ("2026-02-28T24", ACCEPTED),
    ("2026-02-28T2400Z", ACCEPTED),
    ("2026-02-28T24:00:00.000Z", ACCEPTED),
    ("2026-02-28T24:01", OUT_OF_RANGE),
    ("2026-02-28T24:30", OUT_OF_RANGE),
    ("2026-02-28T24:00:01Z", OUT_OF_RANGE),
    ("2026-02-28T24:00:00.5Z", OUT_OF_RANGE),
    ("2026-02-28T2401", OUT_OF_RANGE),
    ("2026-02-28T25", OUT_OF_RANGE),
    ("2026-02-28 48:00", OUT_OF_RANGE),
    # minutes up to 59
    ("2026-02-28T12:59", ACCEPTED),
    ("2026-02-28T12:60", OUT_OF_RANGE),
    ("2026-02-28 12:60Z", OUT_OF_RANGE),
    # seconds up to 60, a leap second
    ("2026-02-28T12:00:60", ACCEPTED),
    ("2026-02-28T12:00:61", OUT_OF_RANGE),
    ("2026-02-28T120061Z", OUT_OF_RANGE),
    # an offset, east or west: hours up to 23, minutes and seconds up to 59
    ("2026-02-28T12:00+23:59", ACCEPTED),
    ("2026-02-28T12:00+24:00", OUT_OF_RANGE),
    ("2026-02-28T12:00-0059", ACCEPTED),
    ("2026-02-28T12:00-0060", OUT_OF_RANGE),
    ("2026-02-28T12:00-23", ACCEPTED),
    ("2026-02-28T12:00-24", OUT_OF_RANGE),
    ("2026-02-28T12:00:00-23:59:59", ACCEPTED),
    ("2026-02-28T12:00:00-23:59:60", OUT_OF_RANGE),
    ("2026-02-28 12:00 +05:00", ACCEPTED),
    ("2026-02-28 12:00 -24:00", OUT_OF_RANGE),
    # a time out of range, whatever follows it
    ("2026-02-28T48:00 EST", OUT_OF_RANGE),
    ("2026-02-28T48:00EST", OUT_OF_RANGE),
    ("2026-02-28T48:00Z.", OUT_OF_RANGE),
    ("2026-02-28T48:00Z,", OUT_OF_RANGE),
    ("2026-02-28 48:00;", OUT_OF_RANGE),
    ("2026-02-28T48:00(updated)", OUT_OF_RANGE),
    ("2026-02-28T25:00:00Z (updated)", OUT_OF_RANGE),
    ("2026-02-28T12:00Z.", ACCEPTED),
    ("2026-02-28T12:00:00Z, updated", ACCEPTED),
    # a character outside ASCII where a time has a digit: out of range
    ("2026-02-28T\u0664\u0668:00", OUT_OF_RANGE),  # Arabic-Indic 48
    ("2026-02-28T\uff14\uff18:00", OUT_OF_RANGE),  # fullwidth 48
    ("2026-02-28T12:\u0660\u0660", OUT_OF_RANGE),
    ("2026-02-28T12:00:00.\u0665Z", OUT_OF_RANGE),
    ("2026-02-28T12:00+\u0660\u0665:00", OUT_OF_RANGE),
    ("2026-02-28T12:00:\u0665\u0665", OUT_OF_RANGE),
    # but not glued to minutes or seconds written without a colon: that is text after a time, not a digit
    ("2026-02-28 10:30\uff08\u6708\uff09", ACCEPTED),  # (Mon), in fullwidth parentheses
    ("2026-02-28T10:30\uff08\u6708\uff09", ACCEPTED),
    ("2026-02-28T12:00\u914d\u4fe1", ACCEPTED),  # "delivered"
    ("2026-02-28T10\uff08\u6708\uff09", ACCEPTED),
    ("2026-02-28T12:00:00\u914d\u4fe1", ACCEPTED),
    ("2026-02-28T12:00+09\uff08\u65e5\u672c\uff09", ACCEPTED),  # (Japan) after an offset's hours
    # a date followed directly by a digit, in each form
    ("2026-02-28", ACCEPTED),
    ("2026-02-280", OUT_OF_RANGE),
    ("20260228", ACCEPTED),
    ("202602280", OUT_OF_RANGE),
    ("202602281200", OUT_OF_RANGE),
    ("2026/02/280", OUT_OF_RANGE),
    ("2026-059", ACCEPTED),  # 28 February
    ("2026-0590", OUT_OF_RANGE),
    ("2026-W08", ACCEPTED),  # a week alone: its last day, 22 February
    ("2026-W081", OUT_OF_RANGE),
    ("2026W087", ACCEPTED),  # a week date: the digit after the week is its day
    ("2026W0871", OUT_OF_RANGE),
    ("2026-W08-7", ACCEPTED),
    ("2026-W08-71", OUT_OF_RANGE),
    # whatever the date
    ("2020-01-01T48:00", OUT_OF_RANGE),
    ("2020-01-01T23:59-24:01", OUT_OF_RANGE),
    ("2020-0315", OUT_OF_RANGE),
    # text after a date that is not a time stays as it was: the next day at the latest
    ("2026-02-28 (updated)", ACCEPTED),
    ("2026-02-28 2pm", ACCEPTED),
    ("2026-02-28 12:30pm", ACCEPTED),
    ("2026-02-28 12:00 -30% off", OUT_OF_RANGE),  # a note, read as a time and an offset of -30 hours
    ("2026-02-28 10:30am", ACCEPTED),
    ("2026-03-01 10:30am", MAY_BE_AFTER),  # as before: on 1 or 2 March
    # a character outside ASCII right after a date is not a digit
    ("2026-02-28\uff08\u571f\uff09", ACCEPTED),  # (Sat), in fullwidth parentheses
    ("2026-03-01\uff08\u65e5\uff09", MAY_BE_AFTER),  # (Sun): as before
    ("2026-02-28\u0665", ACCEPTED),
    ("2026-02-28 2026-03-05", ACCEPTED),  # a second date
    ("2026-02-28/2026-03-05", ACCEPTED),
    ("2026-02-28 to 2026-03-05", ACCEPTED),
    ("2026-02-28 1999", ACCEPTED),  # after a space, a bare number is not read as a time
    ("2026-02-28 48 hours later", ACCEPTED),
    ("2026-02-28T12:00:00 EST", ACCEPTED),
    ("2026-02-28Tx", ACCEPTED),
    # no date at the start
    ("spring", ACCEPTED),
    ("Feb 28, 2026 48:00", ACCEPTED),
    ("T48:00", ACCEPTED),
    ("2026-02-30T48:00", ACCEPTED),  # 30 February does not exist
    # values parse_published reads
    ("2026-02-28T23:59:59Z", ACCEPTED),
    ("2026-02-28T20:00:00-05:00", ACCEPTED),  # 1 March 01:00 at UTC
    # refused before for their day: the reason is the same
    ("2026-03-01T25:00:00Z", MAY_BE_AFTER),
    ("2026-03-015", MAY_BE_AFTER),
    ("2026-03-02T48:00", LATER_DATE),
]


def _citation(published: str, evidence: str | None = None) -> None:
    body = search_body(as_of=NOON, candidates=[candidate([citation(URL, published, evidence)])])
    make_client(FakeTransport(ok(body)), FakeSleep()).search("example query", as_of=NOON)


def _merged(published: str, evidence: str | None = None) -> None:
    body = search_body(as_of=NOON, candidates=[candidate([])], merged=[merged_entry(URL, published, evidence)])
    make_client(FakeTransport(ok(body)), FakeSleep()).search("example query", as_of=NOON)


def _page(published: str, status: str = "ok") -> None:
    fetched = page(status=status)
    fetched["published"] = published
    make_client(FakeTransport(fetch_reply(NOON, fetched)), FakeSleep()).fetch([URL], as_of=NOON)


class OutOfRangeTableTests(unittest.TestCase):
    def check(self, call: Callable[[str], None], published: str, outcome: str) -> None:
        if outcome == ACCEPTED:
            call(published)
            return
        with self.assertRaises(SnapshotGuardError) as caught:
            call(published)
        self.assertTrue(str(caught.exception).endswith(outcome), str(caught.exception))

    def test_the_table(self) -> None:
        paths: list[tuple[str, Callable[[str], None]]] = [("citation", _citation), ("merged", _merged), ("page", _page)]
        for published, outcome in ROWS:
            for name, call in paths:
                with self.subTest(published=published, where=name):
                    self.check(call, published, outcome)

    def test_a_page_that_was_not_read_is_checked_too(self) -> None:
        self.check(lambda published: _page(published, status="failed"), "2026-02-28T48:00", OUT_OF_RANGE)

    def test_a_merged_entrys_evidence_check_keeps_its_reason(self) -> None:
        rows: list[tuple[str, str, str]] = [
            ("2026-02-28T48:00", "published_before", CONTRADICTS),  # its last day, 1 March, is not before
            ("2026-02-28T48:00", "same_day", CONTRADICTS),
            ("2026-02-28T48:00", "undated", CONTRADICTS),
            ("2026-0315", "published_before", OUT_OF_RANGE),  # its last day read, 1 February, was before
        ]
        for published, evidence, outcome in rows:
            with self.subTest(published=published, evidence=evidence):
                self.check(lambda p: _merged(p, evidence), published, outcome)

    def test_a_response_refused_for_another_reason_keeps_that_reason(self) -> None:
        cits = [citation(URL, "2026-02-28T48:00"), citation("https://example.com/b", "2026-03-02")]
        body = search_body(as_of=NOON, candidates=[candidate(cits)])
        with self.assertRaises(SnapshotGuardError) as caught:
            make_client(FakeTransport(ok(body)), FakeSleep()).search("example query", as_of=NOON)
        self.assertTrue(str(caught.exception).endswith(PUBLISHED_AFTER), str(caught.exception))

    def test_the_check_takes_linear_time(self) -> None:
        n = 1_000_000
        texts = [
            "2026-02-28T" + "1" * n,
            "2026-02-28T12:00:00." + "9" * n + "x",
            "2026-02-28T12:00:00+05:00." + "9" * n + "x",
            "2026-02-28T12:00:00." + "9" * n + "+05:00." + "9" * n + "x",
            "2026-02-28 " + "12:00 " * (n // 6),
            "2026-0315" + "5" * n,
            "2026-02-28T48:00 " + "x" * n,
            "2026-02-28T48:00:00." + "9" * n + " x",
            "2026-02-28T12:00:00." + "\uff15" * n,
        ]
        for text in texts:
            with self.subTest(text=text[:30]):
                began = time.perf_counter()
                guard._out_of_range(text)
                self.assertLess(time.perf_counter() - began, 1.0)


class ToolLayerTests(unittest.TestCase):
    """The tool layer's own filter keeps `2026-0315` (a date and one more digit is not a timed value to it). Every
    dated call is checked by the guard before the tool layer sees its answer, so the call is stopped and no
    observation holds the page."""

    def test_a_dated_search_or_read_is_stopped(self) -> None:
        for published in ("2026-02-28T48:00", "2026-02-28T23:59-24:01", "2026-0315", "2026-0315 (updated)"):
            search = FakeTransport(search_reply(NOON, entry(URL, published)))
            fetched = page()
            fetched["published"] = published
            read = FakeTransport(fetch_reply(NOON, fetched))
            paths: list[tuple[str, FakeTransport, Callable[[tools.ToolSet], object]]] = [
                ("search", search, lambda ts: ts.search("q")),
                ("read", read, lambda ts: ts.read(URL)),
            ]
            for name, transport, call in paths:
                with self.subTest(published=published, path=name):
                    ts = tools.ToolSet(sync_client(transport), as_of=NOON)
                    with self.assertRaises(SnapshotGuardError) as caught:
                        call(ts)
                    self.assertTrue(str(caught.exception).endswith(OUT_OF_RANGE), str(caught.exception))
                    self.assertEqual(len(transport.calls), 1)  # sent once, and its answer refused

    def test_the_filter_alone_keeps_a_date_followed_by_one_digit(self) -> None:
        self.assertFalse(tools.after_cutoff("2026-0315", NOON_AT))
        self.assertTrue(tools.after_cutoff("2026-02-28T48:00", NOON_AT))
        self.assertTrue(tools.after_cutoff("2026-02-28T23:59-24:01", NOON_AT))


if __name__ == "__main__":
    unittest.main()
