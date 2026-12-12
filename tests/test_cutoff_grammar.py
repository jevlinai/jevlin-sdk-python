"""The cutoff check reads every timestamp it compares with one grammar, and fails closed.

Every expected outcome below is written out by hand: none is computed with `fromisoformat` or depends on the running
Python version, so the same assertions hold on every supported version.
"""
import datetime as dt
import inspect
import unittest

import jevlin.guard as guard
import jevlin.timeutil as timeutil
import jevlin.tools as tools
from jevlin import SnapshotGuardError
from tests.fakes import FakeSleep, FakeTransport, candidate, citation, make_client, ok, search_body
from tests.tool_fixtures import MIDNIGHT, NOON, entry, fetch_reply, page, search_reply, sync_client

UTC = dt.timezone.utc
NOON_AT = dt.datetime(2026, 3, 1, 12, tzinfo=UTC)
MIDNIGHT_AT = dt.datetime(2026, 3, 1, tzinfo=UTC)
URL = "https://example.com/a"

KEPT = "kept"
LEFT_OUT = "left out"
STOPPED = "stopped"  # the cutoff guard refuses the answer before the filter sees it

# (published, outcome) at a noon cutoff, 2026-03-01T12:00:00Z
NOON_TABLE: list[tuple[str | None, str]] = [
    # timed forms the grammar does not read: left out on every day
    ("2026-03-01T13Z", LEFT_OUT),  # an hour alone
    ("2026-03-01T11Z", LEFT_OUT),  # an hour alone, before the cutoff
    ("2026-03-01T1300Z", LEFT_OUT),  # a basic time
    ("20260301T110000Z", LEFT_OUT),  # a basic date and time
    ("2026-03-01T11.5Z", LEFT_OUT),  # a fraction of an hour
    ("2026-03-01T11:30.5Z", LEFT_OUT),  # a fraction of a minute
    ("2026-03-01T11:00:00.Z", LEFT_OUT),  # a point with no digits
    ("2026-03-01T11:00:00 UTC", LEFT_OUT),  # a zone name
    ("2026-03-01T12:30:00 UTC", LEFT_OUT),
    ("2026-03-01T11:00:00 EST", STOPPED),  # a zone name west of UTC may be on the next UTC day
    ("2026-02-28T11:00:00 EST", LEFT_OUT),
    ("2026-03-01T24:00:00Z", STOPPED),  # 24:00 is the next day
    ("2026-02-28T24:00:00Z", LEFT_OUT),
    ("2026-03-01T25:00:00Z", STOPPED),
    ("2026-02-28T25:00:00Z", LEFT_OUT),
    ("2026-03-01T11:59:60Z", LEFT_OUT),  # a leap second
    ("2026-02-28T23:59:60Z", LEFT_OUT),
    ("2026-02-28T11:61:00Z", LEFT_OUT),  # a field out of range
    ("2026-02-30T11:00:00Z", LEFT_OUT),  # a day that does not exist
    ("2026-03-01T11:00:00+24:00", LEFT_OUT),  # an offset out of range
    ("2026-03-01T1١:00:00Z", STOPPED),  # a digit that is not ASCII
    ("2026-02-28T1١:00:00Z", LEFT_OUT),
    ("٢٠٢٦-02-28T11:00:00Z", LEFT_OUT),
    # timed values the grammar reads: strictly after the cutoff instant is left out
    ("2026-03-01T12:00:00Z", KEPT),  # an equal instant
    ("2026-03-01T12:00Z", KEPT),
    ("2026-03-01T13:00:00+01:00", KEPT),
    ("2026-03-01T07:00:00-05:00", KEPT),
    ("2026-03-01T13:00:00+0100", KEPT),
    ("2026-03-01T13:00:00+01", KEPT),
    ("2026-03-01T17:30:00+05:30:00", KEPT),
    ("2026-03-01t11:00z", KEPT),
    ("2026-03-01T11:00", KEPT),  # no zone reads as UTC
    ("2026-03-01 13:00", LEFT_OUT),
    ("2026-03-01T12:00:01Z", LEFT_OUT),  # a plain later instant
    ("2026-03-01T13:00:01+0100", LEFT_OUT),
    ("2026-03-01T11:59:59.999999Z", KEPT),  # six digits, just before
    ("2026-03-01T12:00:00.000001Z", LEFT_OUT),
    # more than six fraction digits: read to six, and left out from 2 microseconds before the cutoff
    ("2026-03-01T11:59:59.9999970Z", KEPT),  # only a zero cut off
    ("2026-03-01T11:59:59.9999975Z", KEPT),  # 3 microseconds before once cut
    ("2026-03-01T11:59:59.9999985Z", LEFT_OUT),  # 2 microseconds before once cut: it may be after
    ("2026-03-01T12:00:00.0000000Z", KEPT),  # at the cutoff
    ("2026-03-01T12:00:00.0000001Z", LEFT_OUT),  # 100 ns after
    ("2026-03-01T12:00:00,0000001Z", LEFT_OUT),
    ("2026-03-01T12:00:00.000000100Z", LEFT_OUT),
    ("2026-03-01T17:30:00+05:30:00.0000001", LEFT_OUT),  # a fraction in the offset
    ("2026-03-01T12:00:00-00:00:00.0000001", LEFT_OUT),
    # date-only and other text: as before
    ("2026-03-01", KEPT),
    ("2026-03-01Z", KEPT),
    ("2026-02-28", KEPT),
    ("2026-03-02", STOPPED),
    ("2026-02-28 (updated)", KEPT),
    ("spring", KEPT),
    (None, KEPT),
]

# (published, outcome) at a midnight cutoff, 2026-03-01T00:00:00Z
MIDNIGHT_TABLE: list[tuple[str | None, str]] = [
    ("2026-03-01", LEFT_OUT),
    ("2026-02-28", KEPT),
    ("2026-03-01T00:00:00Z", KEPT),
    ("2026-03-01T00:00:01Z", LEFT_OUT),
    ("2026-02-28T23:59:59.999999Z", KEPT),
    ("2026-02-28T23:59:59.9999999Z", LEFT_OUT),
    ("2026-02-28T13Z", LEFT_OUT),
    ("2026-02-28T24:00:00Z", LEFT_OUT),
    ("2026-02-28T23:59:60Z", LEFT_OUT),
]


def _search(cutoff: str, published: str | None) -> tuple[dict[str, object], int]:
    ts = tools.ToolSet(sync_client(FakeTransport(search_reply(cutoff, entry(URL, published)))), as_of=cutoff)
    obs = ts.search("q")
    return obs, ts.stats().dropped_after_cutoff_instant


def _read(cutoff: str, published: str | None) -> tuple[dict[str, object], int]:
    fetched = page()
    if published is not None:
        fetched["published"] = published
    ts = tools.ToolSet(sync_client(FakeTransport(fetch_reply(cutoff, fetched))), as_of=cutoff)
    obs = ts.read(URL)
    return obs, ts.stats().dropped_after_cutoff_instant


class FilterTableTests(unittest.TestCase):
    def check(self, cutoff: str, at: dt.datetime, table: list[tuple[str | None, str]]) -> None:
        for published, outcome in table:
            with self.subTest(published=published, path="after_cutoff"):
                self.assertEqual(tools.after_cutoff(published, at), outcome != KEPT)
            with self.subTest(published=published, path="search"):
                if outcome == STOPPED:
                    with self.assertRaises(SnapshotGuardError):
                        _search(cutoff, published)
                else:
                    obs, dropped = _search(cutoff, published)
                    self.assertEqual((obs["status"], dropped), ("ok", 0) if outcome == KEPT else ("no_results", 1))
            with self.subTest(published=published, path="read"):
                if outcome == STOPPED:
                    with self.assertRaises(SnapshotGuardError):
                        _read(cutoff, published)
                else:
                    obs, dropped = _read(cutoff, published)
                    self.assertEqual((obs["status"], dropped), ("ok", 0) if outcome == KEPT else ("no_content", 1))

    def test_at_a_noon_cutoff(self) -> None:
        self.check(NOON, NOON_AT, NOON_TABLE)

    def test_at_a_midnight_cutoff(self) -> None:
        self.check(MIDNIGHT, MIDNIGHT_AT, MIDNIGHT_TABLE)

    def test_a_date_only_value_on_the_cutoff_day(self) -> None:
        # kept at a cutoff later in the day (the page may come from that morning), left out at a midnight cutoff
        self.assertFalse(tools.after_cutoff("2026-03-01", NOON_AT))
        self.assertTrue(tools.after_cutoff("2026-03-01", MIDNIGHT_AT))
        self.assertEqual(_search(NOON, "2026-03-01")[0]["status"], "ok")
        self.assertEqual(_search(MIDNIGHT, "2026-03-01")[0]["status"], "no_results")
        self.assertEqual(_read(NOON, "2026-03-01")[0]["status"], "ok")
        self.assertEqual(_read(MIDNIGHT, "2026-03-01")[0]["status"], "no_content")

    def test_the_extremes_never_raise(self) -> None:
        earliest = dt.datetime.min.replace(tzinfo=UTC)
        latest = dt.datetime.max.replace(tzinfo=UTC)
        rows: list[tuple[str, dt.datetime, bool]] = [
            ("0001-01-01T00:00:00.0000001Z", earliest, True),  # over-precise at the earliest cutoff: it may be after
            ("0001-01-01T00:00:00+23:59", earliest, False),  # before 0001-01-01 in UTC
            ("9999-12-31T23:59:59-23:59", latest, True),  # after 9999-12-31 in UTC
            ("9999-12-31T23:59:59.999999Z", latest, False),
        ]
        for published, cutoff, after in rows:
            with self.subTest(published=published):
                self.assertEqual(tools.after_cutoff(published, cutoff), after)


def _day(y: int, m: int, d: int) -> int:
    return dt.date(y, m, d).toordinal()


# (published, the day it is written on, the latest UTC day it can fall on): the guard's day read, as ordinals
DAY_TABLE: list[tuple[object, int | None, int | None]] = [
    # date-only: that day
    ("2026-03-01", _day(2026, 3, 1), _day(2026, 3, 1)),
    ("2026-03-01Z", _day(2026, 3, 1), _day(2026, 3, 1)),
    (" 2026-03-01\n", _day(2026, 3, 1), _day(2026, 3, 1)),
    ("2026/03/02", _day(2026, 3, 2), _day(2026, 3, 2)),
    ("20260302", _day(2026, 3, 2), _day(2026, 3, 2)),
    ("2026-W10-1", _day(2026, 3, 2), _day(2026, 3, 2)),
    ("2026-061", _day(2026, 3, 2), _day(2026, 3, 2)),
    # the grammar: the UTC day of the instant
    ("2026-03-01T23:30:00-05:00", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-01T23:30-05:00", _day(2026, 3, 1), _day(2026, 3, 2)),  # no seconds
    ("2026-03-01T23:00:00-0500", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-01T23:00:00-05", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-02T01:00:00+05:00", _day(2026, 3, 2), _day(2026, 3, 1)),
    ("2026-03-01T10:00:00", _day(2026, 3, 1), _day(2026, 3, 1)),  # no zone reads as UTC
    ("2026-03-01 23:59:59.999999Z", _day(2026, 3, 1), _day(2026, 3, 1)),
    # over-precise near midnight: counted 2 microseconds later (written, this one is exactly 2 March 00:00Z)
    ("2026-03-01T23:59:59.9999999-00:00:00.0000001", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-01T23:59:59.9999970Z", _day(2026, 3, 1), _day(2026, 3, 1)),
    # a real date, then text the grammar cannot read: the next day, unless a time before 24:00 at UTC or east of it
    ("2026-03-01T25:00:00Z", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-01T24:00:00Z", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-01T23:59:60Z", _day(2026, 3, 1), _day(2026, 3, 1)),  # a leap second is its own day's last
    ("2026-03-01T13Z", _day(2026, 3, 1), _day(2026, 3, 1)),
    ("2026-03-01T1300", _day(2026, 3, 1), _day(2026, 3, 1)),
    ("2026-03-01T13.5Z", _day(2026, 3, 1), _day(2026, 3, 1)),
    ("2026-03-01T13:00:00 UTC", _day(2026, 3, 1), _day(2026, 3, 1)),
    ("2026-03-01T13:00:00GMT", _day(2026, 3, 1), _day(2026, 3, 1)),
    ("2026-03-01T23:00:00+25:00", _day(2026, 3, 1), _day(2026, 3, 1)),  # east of UTC: earlier
    ("2026-03-01T23:00:00-25:00", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-01T13:00:00 EST", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-01T1٣:00:00Z", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-01Tgarbage", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-01 (updated)", _day(2026, 3, 1), _day(2026, 3, 2)),
    ("2026-03-01junk", _day(2026, 3, 1), _day(2026, 3, 2)),
    # anything else: the first ten characters as an ISO week date, as before; a week alone is its last day
    ("2026-W10-1T10:00Z", _day(2026, 3, 2), _day(2026, 3, 2)),
    ("2026W101", _day(2026, 3, 2), _day(2026, 3, 2)),
    ("2026-W10", _day(2026, 3, 8), _day(2026, 3, 8)),
    ("2026W10", _day(2026, 3, 8), _day(2026, 3, 8)),
    ("2026-W101", None, None),  # hyphens in one place only
    ("20260302T100000Z", None, None),
    ("2026-02-30T10:00:00Z", None, None),
    ("٢٠٢٦-٠٣-٠٢", None, None),
    ("spring", None, None),
    ("", None, None),
    (None, None, None),
    (20260302, None, None),
    # past either end of the calendar
    ("9999-12-31T23:00:00-05:00", _day(9999, 12, 31), _day(9999, 12, 31) + 1),
    ("9999-12-31T23:59:60Z", _day(9999, 12, 31), _day(9999, 12, 31)),
    ("9999-12-31Tx", _day(9999, 12, 31), _day(9999, 12, 31) + 1),
    ("0001-01-01T00:00:00+01:00", 1, 0),
]


def _guarded_search(cutoff: str, published: object) -> None:
    cit = citation()
    cit["published"] = published
    body = search_body(as_of=cutoff, candidates=[candidate([cit])])
    make_client(FakeTransport(ok(body)), FakeSleep()).search("example query", as_of=cutoff)


def _guarded_read(cutoff: str, published: object) -> None:
    fetched = page()
    fetched["published"] = published
    make_client(FakeTransport(fetch_reply(cutoff, fetched)), FakeSleep()).fetch([URL], as_of=cutoff)


class GuardDayTests(unittest.TestCase):
    def test_the_day_read(self) -> None:
        for published, written, latest in DAY_TABLE:
            with self.subTest(published=published):
                read = guard._day_read(published)
                self.assertEqual(read, None if written is None else (written, latest))

    def test_the_guard_refuses_a_day_read_after_the_cutoffs_day(self) -> None:
        # (published, why it is refused under a 1 March noon cutoff, or None when it is accepted)
        rows: list[tuple[object, str | None]] = [
            ("2026-03-01T25:00:00Z", "published text may be after the cutoff's UTC day"),
            ("2026-03-01T24:00:00Z", "published text may be after the cutoff's UTC day"),
            ("2026-03-01T23:30-05:00", "published text may be after the cutoff's UTC day"),
            ("2026-03-01T23:59:59.9999999-00:00:00.0000001", "published text may be after the cutoff's UTC day"),
            ("2026-03-01T13:00:00 EST", "published text may be after the cutoff's UTC day"),
            ("2026-03-01Tgarbage", "published text may be after the cutoff's UTC day"),
            ("2026-03-01T23:30:00-05:00", "a result is published after the cutoff's UTC day"),
            ("2026-03-02T10:00", "published text starts with a date after the cutoff's UTC day"),
            ("2026/03/02", "published text starts with a date after the cutoff's UTC day"),
            ("2026-W10-1T10:00Z", "published text starts with a date after the cutoff's UTC day"),
            ("2026-03-01T23:59:60Z", None),
            ("2026-03-01T13Z", None),
            ("2026-03-01T13:00:00 UTC", None),
            ("2026-03-01T23:00:00+0100", None),
            ("2026-03-02T01:00:00+05:00", None),
            ("2026-02-28T25:00:00Z", None),
            ("2026-03-01", None),
            ("2026-03-01Z", None),
            ("20260302T100000Z", None),
            ("spring", None),
        ]
        for published, reason in rows:
            for name, call in (("search", _guarded_search), ("read", _guarded_read)):
                with self.subTest(published=published, path=name):
                    if reason is None:
                        call(NOON, published)
                    else:
                        with self.assertRaises(SnapshotGuardError) as caught:
                            call(NOON, published)
                        self.assertIn(reason, str(caught.exception))

    def test_a_cutoff_on_the_last_day_still_refuses_a_value_after_it(self) -> None:
        last = "9999-12-31T23:59:59Z"
        with self.assertRaises(SnapshotGuardError):
            _guarded_search(last, "9999-12-31T23:00:00-05:00")
        _guarded_search(last, "9999-12-31T23:00:00Z")


# (saved_at, outcome) under a noon cutoff at "second" precision
ACCEPTED = "accepted"
UNREADABLE = "stopped: a copy's saved_at cannot be read"
LATE = "stopped: a copy was saved after the cutoff"
SAVED_AT_TABLE: list[tuple[object, str]] = [
    ("2026-03-01T12:00:00Z", ACCEPTED),  # an equal instant
    ("2026-03-01T12:00:00.000000Z", ACCEPTED),
    ("2026-03-01T13:00:00+01:00", ACCEPTED),
    ("2026-03-01t11:00:00.5z", ACCEPTED),
    ("2026-03-01T11:59:59.999999Z", ACCEPTED),  # six digits, just before
    ("2026-03-01T12:00:00.000001Z", LATE),
    ("2026-03-01T12:00:01Z", LATE),  # a plain later instant
    ("2026-03-01T07:00:01-05:00", LATE),
    # more than six fraction digits: refused before, at and after the cutoff, never cut to the cutoff
    ("2026-03-01T11:59:59.9999999Z", UNREADABLE),
    ("2026-03-01T12:00:00.0000000Z", UNREADABLE),
    ("2026-03-01T12:00:00.0000001Z", UNREADABLE),  # 100 ns after
    ("2026-03-01T12:00:00.000000100Z", UNREADABLE),
    # other forms
    ("2026-03-01 11:00:00Z", UNREADABLE),  # a space for the T
    ("2026-03-01T11:00:00,5Z", UNREADABLE),
    ("2026-03-01T11:00Z", UNREADABLE),
    ("2026-03-01T11:00:00", UNREADABLE),
    ("2026-03-01T12:00:00+0100", UNREADABLE),
    ("2026-03-01T12:00:00+01", UNREADABLE),
    ("2026-03-01T12:00:00+01:00:00", UNREADABLE),
    ("2026-03-01T24:00:00Z", UNREADABLE),
    ("2026-02-28T23:59:60Z", UNREADABLE),
    ("2026-03-01T11:00:00+24:00", UNREADABLE),
    ("2026-03-01T1١:00:00Z", UNREADABLE),
    (" 2026-03-01T11:00:00Z", UNREADABLE),
    ("0001-01-01T00:00:00+01:00", UNREADABLE),  # before 0001-01-01 in UTC
]


def _saved_read(saved_at: object) -> None:
    fetched = page()
    fetched.update(saved_at=saved_at, saved_basis="capture", saved_precision="second")
    make_client(FakeTransport(fetch_reply(NOON, fetched)), FakeSleep()).fetch([URL], as_of=NOON)


def _saved_search(saved_at: object) -> None:
    cit = citation()
    cit["saved_at"] = saved_at
    cand = candidate([cit])
    cand.update(saved_basis="capture", saved_precision="second")
    body = search_body(as_of=NOON, candidates=[cand])
    make_client(FakeTransport(ok(body)), FakeSleep()).search("example query", as_of=NOON)


class SavedAtTableTests(unittest.TestCase):
    def test_the_table(self) -> None:
        for saved_at, outcome in SAVED_AT_TABLE:
            for name, call in (("read", _saved_read), ("search", _saved_search)):
                with self.subTest(saved_at=saved_at, path=name):
                    if outcome == ACCEPTED:
                        call(saved_at)
                    else:
                        with self.assertRaises(SnapshotGuardError) as caught:
                            call(saved_at)
                        self.assertTrue(str(caught.exception).endswith(outcome), str(caught.exception))

    def test_the_value_keeps_its_own_offset(self) -> None:
        self.assertEqual(
            timeutil.parse_saved_at("2026-03-01T23:30:00.25-05:00"),
            dt.datetime(2026, 3, 1, 23, 30, 0, 250000, tzinfo=dt.timezone(-dt.timedelta(hours=5))),
        )
        self.assertEqual(timeutil.parse_saved_at("2026-03-01t11:00:00z"), dt.datetime(2026, 3, 1, 11, tzinfo=UTC))


class ParseZTests(unittest.TestCase):
    def test_the_table(self) -> None:
        good: list[tuple[str, dt.datetime]] = [
            ("2026-03-01T12:00:00Z", dt.datetime(2026, 3, 1, 12, tzinfo=UTC)),
            ("2026-03-01T23:59:59.5Z", dt.datetime(2026, 3, 1, 23, 59, 59, 500000, tzinfo=UTC)),
            ("2026-03-01T00:00:00.123456Z", dt.datetime(2026, 3, 1, 0, 0, 0, 123456, tzinfo=UTC)),
            ("0001-01-01T00:00:00Z", dt.datetime(1, 1, 1, tzinfo=UTC)),
            ("9999-12-31T23:59:59.999999Z", dt.datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)),
        ]
        for text, expected in good:
            with self.subTest(text=text):
                self.assertEqual(timeutil.parse_z(text), expected)
        bad: list[object] = [
            "2026-03-01T24:00:00Z",
            "2026-02-28T24:00:00Z",
            "2026-03-01T23:59:60Z",
            "2026-03-01T12:00:00.1234567Z",
            "2026-03-01T12:00:00.0000000Z",
            "2026-03-01T12:00:00,5Z",
            "2026-03-01T12:00:00.Z",
            "2026-03-01 12:00:00Z",
            "2026-03-01t12:00:00Z",
            "2026-03-01T12:00:00z",
            "2026-03-01T12:00:00+00:00",
            "2026-03-01T12:00Z",
            "2026-03-01T12:00:00",
            "2026-02-30T12:00:00Z",
            "2026-03-01T12:60:00Z",
            "2026-03-01T1٢:00:00Z",
            " 2026-03-01T12:00:00Z",
            "2026-03-01T12:00:00Z\n",
            "",
            None,
            20260301,
        ]
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    timeutil.parse_z(value)


class DateOnlyTests(unittest.TestCase):
    def test_the_forms(self) -> None:
        rows: list[tuple[str, dt.date | None]] = [
            ("2026-03-01", dt.date(2026, 3, 1)),
            ("2026/03/01", dt.date(2026, 3, 1)),
            ("20260301", dt.date(2026, 3, 1)),
            ("2026-W09-7", dt.date(2026, 3, 1)),
            ("2020-W53-7", dt.date(2021, 1, 3)),
            ("2026-060", dt.date(2026, 3, 1)),
            ("2024-366", dt.date(2024, 12, 31)),
            ("9999-W52-5", dt.date(9999, 12, 31)),
            ("2025-366", None),
            ("2026-000", None),
            ("2026-02-29", None),
            ("0000-01-01", None),
            ("2026-W54-1", None),
            ("2026-W10-0", None),
            ("9999-W52-7", None),  # past 9999-12-31
            ("2026-0301", None),
            ("2026W101", None),
            ("٢٠٢٦-03-01", None),
        ]
        for text, expected in rows:
            with self.subTest(text=text):
                self.assertEqual(timeutil.date_only(text), expected)


class NoVersionDependentParserTests(unittest.TestCase):
    def test_the_cutoff_path_never_calls_fromisoformat(self) -> None:
        for module in (tools, guard, timeutil):
            source = inspect.getsource(module)
            with self.subTest(module=module.__name__):
                self.assertNotIn("fromisoformat(", source)
                self.assertNotIn("version_info", source)


if __name__ == "__main__":
    unittest.main()
