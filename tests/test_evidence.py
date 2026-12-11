"""Typed results, parse_published, as_of handling."""
import dataclasses
import datetime as dt
import os
import sys
import time
import unittest
from typing import Any

from jevlin import AsOfCounts, DateEvidence, MergedPage, UnexpectedResponse
from jevlin.timeutil import fmt_z, parse_cutoff, parse_instant, parse_published
from tests.fakes import (
    CUTOFF,
    FakeSleep,
    FakeTransport,
    candidate,
    citation,
    make_client,
    merged_entry,
    ok,
    search_body,
)


class TypingTests(unittest.TestCase):
    def test_a_dated_response_parses_to_typed_members(self) -> None:
        body = search_body(
            candidates=[candidate([citation(published="2026-02-28", evidence="published_before")])],
            merged=[
                merged_entry(published="2026-03-01", evidence="same_day"),
                merged_entry(url="https://example.com/b", evidence="undated"),
            ],
        )
        body["filters_applied"] = {
            "as_of": {
                "cutoff": CUTOFF,
                "dropped": 2,
                "dropped_undated": 0,
                "published_before": 1,
                "same_day": 1,
                "undated": 1,
                "source": "key",
            }
        }
        res = make_client(FakeTransport(ok(body)), FakeSleep()).search("example query", as_of=CUTOFF, view="merged")
        self.assertIs(res.candidates[0].citations[0].date_evidence, DateEvidence.PUBLISHED_BEFORE)
        self.assertIs(res.merged[0].date_evidence, DateEvidence.SAME_DAY)
        self.assertIs(res.merged[1].date_evidence, DateEvidence.UNDATED)
        self.assertEqual(res.merged[0].snippet, "Example snippet.")
        self.assertEqual(res.merged[0].published, dt.datetime(2026, 3, 1, tzinfo=dt.UTC))
        self.assertIsNone(res.merged[1].published)
        fa = res.filters_applied
        assert fa is not None
        self.assertEqual(
            (fa.cutoff, fa.dropped, fa.dropped_undated, fa.published_before, fa.same_day, fa.undated, fa.source),
            (dt.datetime(2026, 3, 1, tzinfo=dt.UTC), 2, 0, 1, 1, 1, "key"),
        )
        self.assertEqual(res.as_of, dt.datetime(2026, 3, 1, tzinfo=dt.UTC))
        self.assertEqual(res.usage.cost_micros if res.usage else None, 5000)

    def test_a_live_response_has_no_evidence_and_no_counts(self) -> None:
        body = search_body(as_of=None, merged=[merged_entry()])
        res = make_client(FakeTransport(ok(body)), FakeSleep()).search("example query", view="merged")
        self.assertIsNone(res.filters_applied)
        self.assertIsNone(res.as_of)
        self.assertIsNone(res.merged[0].date_evidence)
        self.assertIsNone(res.candidates[0].citations[0].date_evidence)

    def test_an_unknown_evidence_value_is_an_unexpected_response_without_the_body(self) -> None:
        body = search_body(as_of=None, candidates=[candidate([citation(evidence="future-value-xyz")])])
        with self.assertRaises(UnexpectedResponse) as cm:
            make_client(FakeTransport(ok(body)), FakeSleep()).search("example query")
        self.assertNotIn("future-value-xyz", str(cm.exception))
        self.assertNotIn("example.com", str(cm.exception))
        self.assertEqual(cm.exception.request_id, "req-0001")

    def test_a_citation_without_a_url_is_an_unexpected_response(self) -> None:
        body = search_body(as_of=None, candidates=[candidate([{"title": "Example title 1"}])])
        with self.assertRaises(UnexpectedResponse):
            make_client(FakeTransport(ok(body)), FakeSleep()).search("example query")

    def test_missing_title_and_snippet_become_empty(self) -> None:
        body = search_body(as_of=None, candidates=[candidate([{"url": "https://example.com/a"}])])
        res = make_client(FakeTransport(ok(body)), FakeSleep()).search("example query")
        c = res.candidates[0].citations[0]
        self.assertEqual((c.title, c.snippet), ("", ""))

    def test_a_published_that_is_not_a_date_is_none(self) -> None:
        body = search_body(as_of=None, candidates=[candidate([citation(published="not a date")])])
        res = make_client(FakeTransport(ok(body)), FakeSleep()).search("example query")
        self.assertIsNone(res.candidates[0].citations[0].published)

    def test_the_dataclasses_are_frozen_and_raw_keeps_unmodelled_keys(self) -> None:
        body = search_body(as_of=None)
        body["signals"] = {"x": 1}
        res = make_client(FakeTransport(ok(body)), FakeSleep()).search("example query")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            res.request_id = "other"  # type: ignore[misc]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            res.candidates[0].citations[0].url = "x"  # type: ignore[misc]
        self.assertEqual(res.raw["signals"], {"x": 1})
        with self.assertRaises(TypeError):
            res.raw["new"] = 1  # type: ignore[index]

    def test_asofcounts_and_mergedpage_are_exported(self) -> None:
        self.assertTrue(dataclasses.is_dataclass(AsOfCounts))
        self.assertTrue(dataclasses.is_dataclass(MergedPage))


class ParsePublishedTests(unittest.TestCase):
    def test_edge_inputs_never_raise(self) -> None:
        cases: list[tuple[str, dt.datetime | None]] = [
            ("0001-01-01T00:30:00+01:00", None),
            ("9999-12-31T23:30:00-01:00", None),
            ("2026-03-01T12:00:00.123456789Z", dt.datetime(2026, 3, 1, 12, 0, 0, 123456, tzinfo=dt.UTC)),
            ("2026-W09", None),
            ("2026-03-01T12", None),
            ("", None),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_published(text), expected)

    def test_valid_forms(self) -> None:
        self.assertEqual(parse_published("2026-03-01"), dt.datetime(2026, 3, 1, tzinfo=dt.UTC))
        self.assertEqual(parse_published("2026-03-01T23:30:00-05:00"), dt.datetime(2026, 3, 2, 4, 30, tzinfo=dt.UTC))
        self.assertEqual(parse_published("2026-03-01 10:00:00z"), dt.datetime(2026, 3, 1, 10, tzinfo=dt.UTC))
        self.assertEqual(parse_published("2026-03-01t10:00:00+00:00"), dt.datetime(2026, 3, 1, 10, tzinfo=dt.UTC))

    def test_rejected_forms(self) -> None:
        bad: list[Any] = [
            "2026-03-01T10:00:00",  # no zone
            "2026-03-01T10:00:00+0100",
            "2026-03-01T10:00:00+25:00",
            "2026-03-01T10:00:00+01:60",
            "2026-13-01",
            "2026-02-30",
            "2026-03-01T24:00:00Z",
            "2026-03-01T10:00:60Z",
            " 2026-03-01",
            "2026-03-01\n",
            "٢026-03-01",
            None,
            20260301,
            b"2026-03-01",
        ]
        for text in bad:
            with self.subTest(text=repr(text)):
                self.assertIsNone(parse_published(text))

    def test_parse_instant_needs_a_time_and_a_zone(self) -> None:
        self.assertIsNone(parse_instant("2026-03-01"))
        self.assertEqual(parse_instant(CUTOFF), dt.datetime(2026, 3, 1, tzinfo=dt.UTC))


class CutoffTests(unittest.TestCase):
    def test_naive_and_fractional_cutoffs_are_refused(self) -> None:
        bad: list[Any] = [
            dt.datetime(2026, 3, 1),
            dt.datetime(2026, 3, 1, 0, 0, 0, 5, tzinfo=dt.UTC),
            "2026-03-01T00:00:00",
            "2026-03-01T00:00:00.5Z",
            "2026-03-01T00:00:00.0000001Z",
            "2026-03-01",
            "yesterday",
            20260301,
            None,
        ]
        for value in bad:
            with self.subTest(value=repr(value)):
                with self.assertRaises(ValueError):
                    parse_cutoff(value)
                transport = FakeTransport(ok(search_body()))
                if value is not None:
                    with self.assertRaises(ValueError):
                        make_client(transport, FakeSleep()).search("example query", as_of=value)
                    self.assertEqual(transport.calls, [])

    def test_zero_fraction_and_offsets_are_accepted(self) -> None:
        self.assertEqual(parse_cutoff("2026-03-01T00:00:00.000Z"), dt.datetime(2026, 3, 1, tzinfo=dt.UTC))
        self.assertEqual(
            parse_cutoff(dt.datetime(2026, 3, 1, 1, tzinfo=dt.timezone(dt.timedelta(hours=1)))),
            dt.datetime(2026, 3, 1, tzinfo=dt.UTC),
        )
        self.assertEqual(fmt_z(parse_cutoff("2026-03-01T01:00:00+01:00")), "2026-03-01T00:00:00Z")

    def test_a_naive_datetime_is_refused_under_a_non_utc_tz_not_taken_as_local(self) -> None:
        if sys.platform == "win32":
            self.skipTest("time.tzset is POSIX only")
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        try:
            with self.assertRaises(ValueError):
                parse_cutoff(dt.datetime(2026, 3, 1, 9, 0, 0))
            transport = FakeTransport(ok(search_body()))
            with self.assertRaises(ValueError):
                make_client(transport, FakeSleep()).search("example query", as_of=dt.datetime(2026, 3, 1, 9, 0, 0))
            self.assertEqual(transport.calls, [])
        finally:
            if old is None:
                del os.environ["TZ"]
            else:
                os.environ["TZ"] = old
            time.tzset()


if __name__ == "__main__":
    unittest.main()
