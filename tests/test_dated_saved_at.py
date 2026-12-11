"""A copy saved after the cutoff is refused, for a read page and for a search citation."""
import unittest

from jevlin import SnapshotGuardError
from tests.fakes import FakeSleep, FakeTransport, candidate, citation, fetch_body, make_client, merged_entry, ok, search_body

URL = "https://example.com/a"
MIDNIGHT = "2026-03-01T00:00:00Z"
NOON = "2026-03-01T12:00:00Z"


def page(**extra: object) -> dict[str, object]:
    base: dict[str, object] = {
        "source_id": "s_" + "0" * 32,
        "url": URL,
        "title": "Example title 1",
        "status": "ok",
        "content": "Example text.",
        "provider": "wikipedia",
    }
    return base | extra


def read(cutoff: str, **extra: object) -> None:
    transport = FakeTransport(ok(fetch_body(as_of=cutoff, pages=[page(**extra)])))
    make_client(transport, FakeSleep()).fetch([URL], as_of=cutoff)


def search_candidate(cutoff: str, cand: dict[str, object], cit: dict[str, object]) -> None:
    cand = cand | {"citations": [cit]}
    transport = FakeTransport(ok(search_body(as_of=cutoff, candidates=[cand])))
    make_client(transport, FakeSleep()).search("example query", as_of=cutoff)


def read_search(cutoff: str, *, saved_at: object = None, basis: str | None = None, precision: object = None) -> None:
    cand = candidate()
    if basis is not None:
        cand["saved_basis"] = basis
    if precision is not None:
        cand["saved_precision"] = precision
    cit = citation()
    if saved_at is not None:
        cit["saved_at"] = saved_at
    search_candidate(cutoff, cand, cit)


def read_page(cutoff: str, *, saved_at: object = None, basis: str | None = None, precision: object = None) -> None:
    extra: dict[str, object] = {}
    if saved_at is not None:
        extra["saved_at"] = saved_at
    if basis is not None:
        extra["saved_basis"] = basis
    if precision is not None:
        extra["saved_precision"] = precision
    read(cutoff, **extra)


CALLS = (("read", read_page), ("search", read_search))


class SavedAtTests(unittest.TestCase):
    def accepted(self, call: object, cutoff: str, **kw: object) -> None:
        call(cutoff, **kw)  # type: ignore[operator]

    def refused(self, call: object, cutoff: str, **kw: object) -> str:
        with self.assertRaises(SnapshotGuardError) as caught:
            call(cutoff, **kw)  # type: ignore[operator]
        return str(caught.exception)

    def test_second_precision_one_second_after_the_cutoff_is_refused_and_equal_is_kept(self) -> None:
        for name, call in CALLS:
            with self.subTest(call=name):
                self.accepted(call, MIDNIGHT, saved_at=MIDNIGHT, basis="capture", precision="second")
                self.accepted(call, NOON, saved_at="2026-03-01T11:59:59Z", basis="capture", precision="second")
                self.accepted(call, NOON, saved_at=NOON, basis="capture", precision="second")
                msg = self.refused(call, NOON, saved_at="2026-03-01T12:00:01Z", basis="capture", precision="second")
                self.assertTrue(msg.endswith("stopped: a copy was saved after the cutoff"), msg)
                self.refused(call, MIDNIGHT, saved_at="2026-03-01T00:00:01Z", basis="capture", precision="second")

    def test_the_comparison_is_of_instants_in_any_offset(self) -> None:
        for name, call in CALLS:
            with self.subTest(call=name):
                self.accepted(call, NOON, saved_at="2026-03-01T13:00:00+01:00", precision="second")
                self.refused(call, NOON, saved_at="2026-03-01T13:00:01+01:00", precision="second")
                self.accepted(call, NOON, saved_at="2026-03-01t11:00:00z", precision="second")

    def test_day_precision_needs_the_whole_day_to_be_over(self) -> None:
        for name, call in CALLS:
            with self.subTest(call=name):
                # a midnight cutoff: the day before is over, the cutoff's own day is not
                self.accepted(call, MIDNIGHT, saved_at="2026-02-28T00:00:00Z", precision="day")
                self.refused(call, MIDNIGHT, saved_at="2026-03-01T00:00:00Z", precision="day")
                # a midday cutoff: the same day is still not over
                self.accepted(call, NOON, saved_at="2026-02-28T00:00:00Z", precision="day")
                self.refused(call, NOON, saved_at="2026-03-01T00:00:00Z", precision="day")
                self.refused(call, NOON, saved_at="2026-03-02T00:00:00Z", precision="day")

    def test_an_unreadable_saved_at_is_refused(self) -> None:
        for name, call in CALLS:
            unreadable: tuple[object, ...] = (
                "yesterday", "2026-02-28", "2026-02-28T00:00:00", "2026-02-28 00:00:00 UTC", 20260228, ["x"], "", {},
            )
            for bad in unreadable:
                with self.subTest(call=name, bad=bad):
                    msg = self.refused(call, NOON, saved_at=bad, basis="provider_snapshot", precision="second")
                    self.assertTrue(msg.endswith("stopped: a copy's saved_at cannot be read"), msg)

    def test_absent_saved_at_is_refused_when_the_basis_promised_one(self) -> None:
        for name, call in CALLS:
            for basis in ("capture", "revision", "filing", "version"):
                with self.subTest(call=name, basis=basis):
                    msg = self.refused(call, NOON, basis=basis, precision="second")
                    self.assertTrue(msg.endswith("stopped: a copy has no saved_at though its basis promises one"), msg)

    def test_absent_saved_at_is_kept_for_any_other_basis(self) -> None:
        for name, call in CALLS:
            for basis in ("provider_snapshot", "a_basis_not_yet_known", None):
                with self.subTest(call=name, basis=basis):
                    self.accepted(call, NOON, basis=basis, precision="none")

    def test_a_day_with_an_offset_is_judged_by_its_own_day(self) -> None:
        for name, call in CALLS:
            with self.subTest(call=name):
                # 2026-03-01 in +05:00 runs to 2026-03-01T19:00Z, so a midnight or noon cutoff on that day is too early
                self.refused(call, MIDNIGHT, saved_at="2026-03-01T00:00:00+05:00", precision="day")
                self.refused(call, NOON, saved_at="2026-03-01T00:00:00+05:00", precision="day")
                self.accepted(call, "2026-03-01T19:00:00Z", saved_at="2026-03-01T00:00:00+05:00", precision="day")
                self.refused(call, "2026-03-01T18:59:59Z", saved_at="2026-03-01T00:00:00+05:00", precision="day")
                # a value late in its own day is on that day even where UTC has moved on
                self.accepted(call, "2026-03-02T05:00:00Z", saved_at="2026-03-01T23:30:00-05:00", precision="day")
                self.refused(call, "2026-03-02T04:59:59Z", saved_at="2026-03-01T23:30:00-05:00", precision="day")
                # east of UTC, early in its own day: the own day is over before the UTC day it falls on
                self.accepted(call, "2026-03-01T23:00:00Z", saved_at="2026-03-01T01:00:00+05:00", precision="day")

    def test_the_precision_is_case_folded(self) -> None:
        for name, call in CALLS:
            for spelling in ("DAY", "Day", "dAy"):
                with self.subTest(call=name, precision=spelling):
                    self.refused(call, MIDNIGHT, saved_at=MIDNIGHT, precision=spelling)
                    self.accepted(call, MIDNIGHT, saved_at="2026-02-28T00:00:00Z", precision=spelling)
            with self.subTest(call=name, precision="SECOND"):
                self.accepted(call, NOON, saved_at=NOON, precision="SECOND")
                self.refused(call, NOON, saved_at="2026-03-01T12:00:01Z", precision="SECOND")

    def test_hour_precision_is_compared_as_an_instant(self) -> None:
        saved = "2026-01-15T23:00:00Z"
        for name, call in CALLS:
            with self.subTest(call=name):
                self.accepted(call, saved, saved_at=saved, precision="hour")
                self.accepted(call, "2026-01-15T23:59:59Z", saved_at=saved, precision="hour")
                self.accepted(call, "2026-01-15T23:00:00Z", saved_at=saved, precision="HOUR")
                self.refused(call, "2026-01-15T22:59:59Z", saved_at=saved, precision="hour")

    def test_only_ascii_case_is_folded(self) -> None:
        for name, call in CALLS:
            with self.subTest(call=name):
                # the long s (U+017F) is not an ASCII "s": the precision is unknown, so it is judged as a day
                self.refused(call, NOON, saved_at=MIDNIGHT, precision="\u017fecond")

    def test_an_unknown_precision_is_judged_as_a_day(self) -> None:
        unknown: tuple[object, ...] = ("month", "a_precision_not_yet_known", "", ["day"], 3, {}, "day ")
        for name, call in CALLS:
            for precision in unknown:
                with self.subTest(call=name, precision=precision):
                    self.refused(call, NOON, saved_at=MIDNIGHT, precision=precision)
                    self.refused(call, MIDNIGHT, saved_at=MIDNIGHT, precision=precision)
                    self.accepted(call, MIDNIGHT, saved_at="2026-02-28T00:00:00Z", precision=precision)

    def test_a_value_whose_day_cannot_be_ended_is_refused(self) -> None:
        for name, call in CALLS:
            with self.subTest(call=name):
                self.refused(call, NOON, saved_at="9999-12-31T00:00:00Z", precision="day")

    def test_a_failed_page_has_no_copy_to_check(self) -> None:
        read(NOON, status="failed", content=None, provider=None, reason="no_provider_for_use", saved_basis="revision")

    def test_a_merged_entry_that_names_a_copy_saved_after_the_cutoff_is_refused(self) -> None:
        def merged(saved_at: object) -> None:
            entry = merged_entry() | {"saved_at": saved_at}
            transport = FakeTransport(ok(search_body(as_of=NOON, merged=[entry])))
            make_client(transport, FakeSleep()).search("example query", as_of=NOON, view="merged")

        merged(NOON)
        with self.assertRaises(SnapshotGuardError):
            merged("2026-03-01T12:00:01Z")
        with self.assertRaises(SnapshotGuardError):
            merged("later")


if __name__ == "__main__":
    unittest.main()
