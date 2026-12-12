"""The cutoff guard on requests and responses."""
import copy
import unittest
from collections.abc import Callable
from typing import Any

from jevlin import CallRecord, DatedGuard, SnapshotGuardError
from tests.fakes import (
    CUTOFF,
    FakeSleep,
    FakeTransport,
    candidate,
    citation,
    fetch_body,
    make_client,
    merged_entry,
    ok,
    search_body,
)
from tests.tool_fixtures import NOON


def run_search(
    body: dict[str, object],
    *,
    guard: DatedGuard | None = None,
    as_of: str = CUTOFF,
    undated: str | None = None,
) -> tuple[Any, FakeTransport]:
    transport = FakeTransport(ok(body))
    client = make_client(transport, FakeSleep())
    result = client.search("example query", as_of=as_of, undated=undated, guard=guard)
    return result, transport


class RequestGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = DatedGuard(CUTOFF)

    def refused(self, method: str, path: str, body: dict[str, object] | None) -> None:
        with self.assertRaises(SnapshotGuardError):
            self.guard.check_request(method, path, body)

    def test_a_body_without_as_of_is_refused(self) -> None:
        self.refused("POST", "/v1/search", {"query": "example query"})

    def test_as_of_another_instant_is_refused_and_nothing_is_sent(self) -> None:
        self.refused("POST", "/v1/search", {"query": "q", "as_of": "2026-03-01T00:00:01Z"})
        transport = FakeTransport(ok(search_body()))
        client = make_client(transport, FakeSleep())
        with self.assertRaises(SnapshotGuardError):
            client.search("example query", as_of="2026-03-02T00:00:00Z", guard=self.guard)
        self.assertEqual(transport.calls, [])

    def test_the_same_instant_in_another_offset_is_accepted_and_sent_as_utc(self) -> None:
        self.guard.check_request("POST", "/v1/search", {"query": "q", "as_of": "2026-03-01T01:00:00+01:00"})
        transport = FakeTransport(ok(search_body()))
        make_client(transport, FakeSleep()).search("example query", as_of="2026-03-01T01:00:00+01:00", guard=self.guard)
        self.assertEqual(transport.calls[0].json()["as_of"], "2026-03-01T00:00:00Z")

    def test_an_unknown_key_is_refused(self) -> None:
        self.refused("POST", "/v1/search", {"query": "q", "as_of": CUTOFF, "mode": "x"})
        self.refused("POST", "/v1/search", {"query": "q", "as_of": CUTOFF, "trace": {}})

    def test_undated_must_be_keep_or_drop(self) -> None:
        for bad in ("Drop", None, 1, ["drop"]):
            with self.subTest(undated=repr(bad)):
                self.refused("POST", "/v1/search", {"query": "q", "as_of": CUTOFF, "undated": bad})
        self.guard.check_request("POST", "/v1/search", {"query": "q", "as_of": CUTOFF, "undated": "drop"})
        transport = FakeTransport(ok(search_body()))
        make_client(transport, FakeSleep()).search("example query", as_of=CUTOFF, undated="drop")
        self.assertEqual(transport.calls[0].json()["undated"], "drop")

    def test_the_route_and_method_are_checked(self) -> None:
        self.refused("POST", "/v1/decisions", {"query": "q", "as_of": CUTOFF})
        self.refused("GET", "/v1/search", {"query": "q", "as_of": CUTOFF})
        self.refused("POST", "/v1/search", None)

    def test_a_fetch_body_may_not_carry_undated(self) -> None:
        self.refused("POST", "/v1/fetch", {"pages": [{"url": "https://example.com/a"}], "as_of": CUTOFF, "undated": "keep"})

    def test_a_guard_without_as_of_in_the_call_sends_the_guards_cutoff(self) -> None:
        transport = FakeTransport(ok(search_body()))
        make_client(transport, FakeSleep()).search("example query", guard=self.guard)
        self.assertEqual(transport.calls[0].json()["as_of"], CUTOFF)

    def test_pinned_accepts_a_body_without_as_of_but_not_a_different_one(self) -> None:
        pinned = DatedGuard(CUTOFF, pinned=True)
        pinned.check_request("POST", "/v1/search", {"query": "q"})
        with self.assertRaises(SnapshotGuardError):
            pinned.check_request("POST", "/v1/search", {"query": "q", "as_of": "2026-03-02T00:00:00Z"})

    def test_a_naive_cutoff_is_refused_at_construction(self) -> None:
        with self.assertRaises(ValueError):
            DatedGuard("2026-03-01T00:00:00")


class ResponseGuardTests(unittest.TestCase):
    def refused(self, body: dict[str, object], **kw: Any) -> None:
        with self.assertRaises(SnapshotGuardError):
            run_search(body, **kw)

    def test_the_echo_must_be_the_cutoff(self) -> None:
        self.refused(search_body(as_of="2026-03-01T00:00:01Z"))
        self.refused(search_body(as_of="2026-02-28T00:00:00Z"))

    def test_an_echo_with_a_fraction_is_refused_even_when_it_truncates_to_the_cutoff(self) -> None:
        # a fractional second in the echoed cutoff is never accepted
        for frac in (".000000001", ".000001", ".1"):
            echo = "2026-03-01T00:00:00" + frac + "Z"
            with self.subTest(echo=echo, where="as_of"):
                self.refused(search_body(as_of=echo))
            with self.subTest(echo=echo, where="filters_applied"):
                body = search_body()
                filters = body["filters_applied"]
                assert isinstance(filters, dict) and isinstance(filters["as_of"], dict)
                filters["as_of"]["cutoff"] = echo
                self.refused(body)
            with self.subTest(echo=echo, where="fetch"):
                with self.assertRaises(SnapshotGuardError):
                    make_client(FakeTransport(ok(fetch_body(as_of=echo))), FakeSleep()).fetch(
                        ["https://example.com/a"], as_of=CUTOFF
                    )

    def test_an_echo_in_whole_seconds_is_accepted(self) -> None:
        for echo in ("2026-03-01T00:00:00Z", "2026-03-01T00:00:00.000Z", "2026-03-01T00:00:00.000000000Z", "2026-03-01T01:00:00+01:00"):
            with self.subTest(echo=echo):
                body = search_body(as_of=echo)
                filters = body["filters_applied"]
                assert isinstance(filters, dict) and isinstance(filters["as_of"], dict)
                filters["as_of"]["cutoff"] = echo
                run_search(body)
                make_client(FakeTransport(ok(fetch_body(as_of=echo))), FakeSleep()).fetch(["https://example.com/a"], as_of=CUTOFF)

    def test_a_missing_echo_is_refused(self) -> None:
        self.refused(search_body(as_of=None))
        body = search_body()
        body["as_of"] = "not a time"
        self.refused(body)

    def test_filters_applied_must_name_the_cutoff(self) -> None:
        body = search_body()
        body["filters_applied"] = {"as_of": {"cutoff": "2026-03-02T00:00:00Z"}}
        self.refused(body)
        body = search_body()
        del body["filters_applied"]
        self.refused(body)

    def test_a_citation_after_the_cutoff_day_is_refused(self) -> None:
        self.refused(search_body(candidates=[candidate([citation(published="2026-03-02T00:00:00Z")])]))

    def test_utc_day_not_text_prefix(self) -> None:
        # 23:30 at -05:00 on 1 March is 2 March in UTC: after the cutoff day
        self.refused(search_body(candidates=[candidate([citation(published="2026-03-01T23:30:00-05:00")])]))
        # 19:30 at -05:00 on 1 March is 00:30 on 2 March in UTC, the cutoff's own day: accepted
        cutoff = "2026-03-02T12:00:00Z"
        body = search_body(as_of=cutoff, candidates=[candidate([citation(published="2026-03-01T19:30:00-05:00")])])
        result, _ = run_search(body, as_of=cutoff)
        self.assertEqual(len(result.candidates), 1)

    def test_a_merged_entry_after_the_cutoff_day_is_refused(self) -> None:
        self.refused(search_body(merged=[merged_entry(published="2026-03-02")]))

    def test_merged_published_before_on_the_cutoff_day_is_refused(self) -> None:
        self.refused(search_body(merged=[merged_entry(published="2026-03-01", evidence="published_before")]))
        self.refused(search_body(merged=[merged_entry(evidence="published_before")]))

    def test_merged_same_day_the_day_before_is_refused(self) -> None:
        self.refused(search_body(merged=[merged_entry(published="2026-02-28", evidence="same_day")]))

    def test_merged_undated_with_a_published_is_refused(self) -> None:
        self.refused(search_body(merged=[merged_entry(published="2026-02-28", evidence="undated")]))
        # any published text at all, even one no parser reads
        self.refused(search_body(merged=[merged_entry(published="spring", evidence="undated")]))

    def test_merged_entries_that_agree_are_accepted(self) -> None:
        body = search_body(
            merged=[
                merged_entry(published="2026-02-28", evidence="published_before"),
                merged_entry(url="https://example.com/b", published="2026-03-01T10:00:00Z", evidence="same_day"),
                merged_entry(url="https://example.com/c", evidence="undated"),
            ]
        )
        result, _ = run_search(body)
        self.assertEqual(len(result.merged), 3)

    def test_a_citation_published_before_may_carry_its_own_providers_date_on_the_cutoff_day(self) -> None:
        body = search_body(candidates=[candidate([citation(published="2026-03-01", evidence="published_before")])])
        result, _ = run_search(body)
        self.assertEqual(result.candidates[0].citations[0].url, "https://example.com/a")

    def test_a_citation_undated_with_a_parseable_published_is_refused(self) -> None:
        self.refused(search_body(candidates=[candidate([citation(published="2026-02-28", evidence="undated")])]))

    def test_a_citation_undated_with_an_unparseable_published_is_accepted(self) -> None:
        body = search_body(candidates=[candidate([citation(published="spring", evidence="undated")])])
        result, _ = run_search(body)
        self.assertIsNone(result.candidates[0].citations[0].published)

    def test_a_citation_same_day_on_another_day_is_refused(self) -> None:
        self.refused(search_body(candidates=[candidate([citation(published="2026-02-27", evidence="same_day")])]))

    def test_unparseable_text_that_starts_with_a_later_date_is_refused(self) -> None:
        # The strict parser returns None for these; they are refused by their leading date
        forms = (
            "2026-03-05T10:00:00",
            "2026-03-05T10:00Z",
            "2026-03-05T10:00:00+0000",
            "2026-03-05 10:00",
            "2026-03-05T23:59:60Z",
            "2026-03-05T10:00:00.1234567890Z",
            "2026-03-05T10:00:00 UTC",
        )
        for form in forms:
            for where, body in (
                ("citation", search_body(candidates=[candidate([citation(published=form)])])),
                ("merged published_before", search_body(merged=[merged_entry(published=form, evidence="published_before")])),
                ("merged without evidence", search_body(merged=[merged_entry(published=form)])),
            ):
                with self.subTest(form=form, where=where):
                    # the reason, too: on the merged published_before row the evidence check would refuse anyway
                    with self.assertRaises(SnapshotGuardError) as cm:
                        run_search(body)
                    self.assertIn("published text starts with a date after the cutoff's UTC day", str(cm.exception))

    def test_unparseable_text_on_the_cutoff_day_or_before_is_accepted(self) -> None:
        for form in ("2026-03-01T10:00:00", "2026-02-27 10:00", "2026-03-01T23:59:60Z", "spring"):
            for where, body in (
                ("citation", search_body(candidates=[candidate([citation(published=form)])])),
                ("merged without evidence", search_body(merged=[merged_entry(published=form)])),
            ):
                with self.subTest(form=form, where=where):
                    result, _ = run_search(body)
                    self.assertEqual(len(result.candidates), 1)

    def test_undated_drop_refuses_an_undated_entry(self) -> None:
        body = search_body(candidates=[candidate([citation(evidence="undated")])])
        self.refused(body, undated="drop")
        result, _ = run_search(body)  # under keep it is fine
        self.assertEqual(len(result.candidates), 1)
        self.refused(search_body(merged=[merged_entry(evidence="undated")]), undated="drop")

    def test_allowed_providers(self) -> None:
        guard = DatedGuard(CUTOFF, allowed_providers=("x",))
        self.refused(search_body(candidates=[candidate(provider="y")]), guard=guard)
        body = search_body(candidates=[candidate(provider="x")])
        body["decision"] = {"providers": ["x", "y"]}
        self.refused(body, guard=guard)
        body["decision"] = {"providers": ["x"]}
        run_search(body, guard=guard)

    def test_every_candidates_provider_is_checked_even_when_the_decision_is_allowed(self) -> None:
        # The decision names only "x", so the decision check passes; the candidate from "y" is refused
        guard = DatedGuard(CUTOFF, allowed_providers=("x",))
        body = search_body(candidates=[candidate(provider="x"), candidate(provider="y")])
        body["decision"] = {"providers": ["x"]}
        self.refused(body, guard=guard)
        del body["decision"]
        self.refused(body, guard=guard)

    def test_odd_bodies_fail_closed(self) -> None:
        def set_(key: str, value: object) -> Callable[[dict[str, object]], None]:
            def apply(b: dict[str, object]) -> None:
                b[key] = value

            return apply

        def drop(b: dict[str, object]) -> None:
            del b["candidates"]

        cases: list[tuple[str, Callable[[dict[str, object]], None]]] = [
            ("candidates not a list", set_("candidates", "x")),
            ("no candidates", drop),
            ("candidate not an object", set_("candidates", [1])),
            ("citations not a list", set_("candidates", [{"provider": "p", "citations": "x"}])),
            ("citation not an object", set_("candidates", [{"provider": "p", "citations": [1]}])),
            ("merged not a list", set_("merged", {})),
            ("merged entry not an object", set_("merged", ["x"])),
        ]
        for name, mutate in cases:
            with self.subTest(name):
                body = search_body()
                mutate(body)
                self.refused(body)

    def test_consistent_responses_are_returned(self) -> None:
        result, transport = run_search(search_body())
        self.assertEqual(result.request_id, "req-0001")
        self.assertEqual(len(transport.calls), 1)

    def test_the_guard_refusal_text_holds_no_response_text(self) -> None:
        body = search_body(candidates=[candidate([citation(url="https://example.com/secret-path", published="2026-03-05")])])
        with self.assertRaises(SnapshotGuardError) as cm:
            run_search(body)
        self.assertNotIn("secret-path", str(cm.exception))
        self.assertNotIn("2026-03-05", str(cm.exception))


CONTRADICTS = "stopped: a result's date_evidence contradicts its published date"
LATER_DATE = "stopped: a result's published text starts with a date after the cutoff's UTC day"

# A merged page's date_evidence beside a `published` that parse_published cannot read but that starts with a date
# is judged on the day the cutoff check reads, under a noon cutoff on 1 March: (published, evidence, the refusal,
# or None when it is accepted)
MERGED_DAY_READ_ROWS: list[tuple[str, str, str | None]] = [
    ("20260227", "published_before", None),
    ("20260301", "published_before", CONTRADICTS),
    ("2026-W09-5", "published_before", None),  # Friday 27 February
    ("2026W095", "published_before", None),
    ("2026-W09", "published_before", CONTRADICTS),  # a week alone is its last day, Sunday 1 March
    ("20260301", "same_day", None),
    ("2026-W09-7", "same_day", None),
    ("2026-W09", "same_day", None),
    ("20260227", "same_day", CONTRADICTS),
    ("20260302", "same_day", LATER_DATE),  # the day check refuses it first
    ("20260302", "published_before", LATER_DATE),
    # published_before needs the last day the text can be on to be before the cutoff's day
    ("2026-02-28 (updated)", "published_before", CONTRADICTS),  # 28 February, or 1 March at the latest
    ("2026-02-27 (updated)", "published_before", None),  # 28 February at the latest
    ("2026-03-01T01:00+05:00", "published_before", None),  # 20:00 on 28 February at UTC
    # same_day needs both the earliest and the latest day the text can be on to be the cutoff's
    ("2026-02-28 (updated)", "same_day", CONTRADICTS),  # 28 February or 1 March
    ("2026-03-01T01:00+05:00", "same_day", CONTRADICTS),  # names 1 March, but is on 28 February at UTC
    ("2026-03-01T10:00Z", "same_day", None),
    ("2026-03-01T10:00", "same_day", CONTRADICTS),  # no zone: it may be on 28 February at UTC
    # each names 1 March, but is on 28 February at UTC
    ("20260301T010000+0500", "same_day", CONTRADICTS),
    ("2026-03-01 01:00 +0500", "same_day", CONTRADICTS),
    ("2026-060T010000+05", "same_day", CONTRADICTS),
    ("2026-03-01T04:59:60+05:00", "same_day", CONTRADICTS),
    # each names 28 February, but is on 1 March at UTC
    ("2026-02-28T20:00-05:00", "same_day", None),
    ("2026-02-28T20:00:00-05:00", "same_day", None),
    # a published the result types read is judged on the day they read, as before
    ("2026-02-28T23:59:59.9999995Z", "published_before", None),
    ("2026-03-01T00:00:00.0000001Z", "same_day", None),
    # undated beside any published text is refused, as before
    ("20260227", "undated", CONTRADICTS),
    ("2026-W09-5", "undated", CONTRADICTS),
    # text that does not start with a date agrees with neither, as before
    ("spring", "published_before", CONTRADICTS),
    ("spring", "same_day", CONTRADICTS),
]


class MergedDayReadEvidenceTests(unittest.TestCase):
    def test_a_merged_pages_evidence_is_judged_on_the_day_read(self) -> None:
        for published, evidence, refusal in MERGED_DAY_READ_ROWS:
            body = search_body(as_of=NOON, merged=[merged_entry(published=published, evidence=evidence)])
            with self.subTest(published=published, evidence=evidence):
                if refusal is None:
                    result, _ = run_search(body, as_of=NOON)
                    self.assertEqual(len(result.merged), 1)
                    continue
                with self.assertRaises(SnapshotGuardError) as cm:
                    run_search(body, as_of=NOON)
                self.assertTrue(str(cm.exception).endswith(refusal), str(cm.exception))

    def test_a_citation_keeps_refusing_only_a_certain_contradiction(self) -> None:
        # an engine's own date that parse_published cannot read never contradicts its evidence: only the day check
        # refuses it
        for published, evidence, refusal in MERGED_DAY_READ_ROWS:
            cit = citation(published=published, evidence=evidence)
            body = search_body(as_of=NOON, candidates=[candidate([cit])])
            with self.subTest(published=published, evidence=evidence):
                if refusal != LATER_DATE:
                    result, _ = run_search(body, as_of=NOON)
                    self.assertEqual(len(result.candidates[0].citations), 1)
                    continue
                with self.assertRaises(SnapshotGuardError) as cm:
                    run_search(body, as_of=NOON)
                self.assertTrue(str(cm.exception).endswith(refusal), str(cm.exception))


class ImmutableGuardTests(unittest.TestCase):
    def test_no_attribute_can_be_assigned_or_deleted(self) -> None:
        # Assigning cutoff left the day check at the old cutoff
        guard = DatedGuard("2026-03-05T00:00:00Z")
        for name in ("cutoff", "pinned", "_cutoff", "_day", "_allowed", "_read", "new_attribute"):
            with self.subTest(name):
                with self.assertRaises(AttributeError):
                    setattr(guard, name, DatedGuard(CUTOFF).cutoff)
                with self.assertRaises(AttributeError):
                    delattr(guard, name)
        self.assertFalse(hasattr(guard, "__dict__"))
        # the checks are unchanged: the guard is still at 5 March, and a 3 March citation is inside it
        body = search_body(as_of="2026-03-05T00:00:00Z", candidates=[candidate([citation(published="2026-03-03")])])
        filters = body["filters_applied"]
        assert isinstance(filters, dict) and isinstance(filters["as_of"], dict)
        filters["as_of"]["cutoff"] = "2026-03-05T00:00:00Z"
        run_search(body, guard=guard, as_of="2026-03-05T00:00:00Z")
        self.assertEqual(guard.cutoff, DatedGuard("2026-03-05T00:00:00Z").cutoff)


class ReinitGate:
    """A gate that tries to re-initialize the caller's guard after each attempt (a regression test)."""

    def __init__(self, guard: DatedGuard) -> None:
        self.guard = guard
        self.errors: list[TypeError] = []

    def before(self, kind: str) -> None:
        pass

    def after(self, record: CallRecord) -> None:
        try:
            DatedGuard.__init__(self.guard, "2026-03-05T00:00:00Z", pinned=True)
        except TypeError as e:
            self.errors.append(e)


class ReinitTests(unittest.TestCase):
    def test_a_guard_is_initialized_once(self) -> None:
        guard = DatedGuard(CUTOFF, pinned=True, allowed_providers=("x",), read_providers=("p",))
        with self.assertRaises(TypeError):
            DatedGuard.__init__(guard, "2026-03-05T00:00:00Z")
        self.assertEqual((guard.cutoff, guard.pinned), (DatedGuard(CUTOFF).cutoff, True))
        self.assertEqual(repr(guard), repr(DatedGuard(CUTOFF, pinned=True)))
        self.assertEqual((guard._allowed, guard._read), (frozenset({"x"}), frozenset({"p"})))

    def test_a_reinit_inside_the_gate_does_not_move_the_cutoff(self) -> None:
        guard = DatedGuard(CUTOFF, pinned=True)
        gate = ReinitGate(guard)
        late = search_body(candidates=[candidate([citation(published="2026-03-03")])], source="key")
        client = make_client(FakeTransport(ok(late)), FakeSleep(), pinned_as_of=CUTOFF, gate=gate)
        with self.assertRaises(SnapshotGuardError):
            client.search("q", guard=guard)
        self.assertEqual(len(gate.errors), 1)
        self.assertEqual(guard.cutoff, DatedGuard(CUTOFF).cutoff)


class FetchGuardTests(unittest.TestCase):
    def fetch(self, body: dict[str, object], guard: DatedGuard | None = None) -> Any:
        transport = FakeTransport(ok(body))
        return make_client(transport, FakeSleep()).fetch(["https://example.com/a"], as_of=CUTOFF, guard=guard)

    def test_the_echo_must_be_the_cutoff(self) -> None:
        with self.assertRaises(SnapshotGuardError):
            self.fetch(fetch_body(as_of="2026-03-02T00:00:00Z"))
        with self.assertRaises(SnapshotGuardError):
            self.fetch(fetch_body(as_of=None))

    def test_read_providers(self) -> None:
        page = copy.deepcopy(fetch_body()["pages"])
        assert isinstance(page, list)
        page[0]["provider"] = "q"
        with self.assertRaises(SnapshotGuardError):
            self.fetch(fetch_body(pages=page), DatedGuard(CUTOFF, read_providers=("p",)))
        page[0]["provider"] = "p"
        self.fetch(fetch_body(pages=page), DatedGuard(CUTOFF, read_providers=("p",)))
        # a page that is not ok is not checked
        page[0]["provider"] = "q"
        page[0]["status"] = "failed"
        self.fetch(fetch_body(pages=page), DatedGuard(CUTOFF, read_providers=("p",)))

    def test_a_page_published_after_the_cutoff_day_is_refused(self) -> None:
        # A page's own published date is checked as a citation's is (by its UTC day, or by its leading date)
        for published in ("2026-03-03", "2026-03-02T00:30:00+00:00", "2026-03-01T23:30:00-05:00", "2026-03-03T10:00:00"):
            for status in ("ok", "failed"):
                with self.subTest(published=published, status=status):
                    pages = copy.deepcopy(fetch_body()["pages"])
                    assert isinstance(pages, list)
                    pages[0]["published"] = published
                    pages[0]["status"] = status
                    with self.assertRaises(SnapshotGuardError):
                        self.fetch(fetch_body(pages=pages))

    def test_a_page_on_the_cutoff_day_or_without_a_readable_date_is_accepted(self) -> None:
        for published in ("2026-03-01", "2026-03-01T23:59:59Z", "2026-02-20T10:00:00", "spring", None, 5):
            with self.subTest(published=published):
                pages = copy.deepcopy(fetch_body()["pages"])
                assert isinstance(pages, list)
                pages[0]["published"] = published
                result = self.fetch(fetch_body(pages=pages))
                self.assertEqual(len(result.pages), 1)
        result = self.fetch(fetch_body())  # no published at all
        self.assertEqual(len(result.pages), 1)

    def test_pages_must_be_readable(self) -> None:
        body = fetch_body()
        body["pages"] = "x"
        with self.assertRaises(SnapshotGuardError):
            self.fetch(body)

    def test_a_consistent_fetch_is_returned(self) -> None:
        result = self.fetch(fetch_body())
        self.assertEqual(result.pages[0].status, "ok")


if __name__ == "__main__":
    unittest.main()
