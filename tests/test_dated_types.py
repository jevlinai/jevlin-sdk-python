"""The evidence fields a dated answer carries, parsed from the wire."""
import copy as copy_module
import dataclasses
import datetime as dt
import json
import pickle
import unittest

from jevlin import DateEvidence, FetchedPage, UnexpectedResponse
from tests.fakes import CUTOFF, FakeSleep, FakeTransport, candidate, citation, fetch_body, make_client, ok, search_body

URL = "https://example.com/a"
SAVED = "2026-02-27T10:30:00Z"


def page(**extra: object) -> dict[str, object]:
    base: dict[str, object] = {
        "source_id": "s_" + "0" * 32,
        "url": URL,
        "title": "Example title 1",
        "status": "ok",
        "content": "Example text.",
        "offset": 0,
        "next_offset": None,
        "content_length": 13,
        "provider": "wikipedia",
    }
    return base | extra


def read(*pages: dict[str, object], dated: bool = True) -> list[FetchedPage]:
    """The pages of one read. An undated read has no cutoff guard, so a malformed value reaches the parser."""
    transport = FakeTransport(ok(fetch_body(as_of=CUTOFF if dated else None, pages=list(pages))))
    client = make_client(transport, FakeSleep())
    return list((client.fetch([URL], as_of=CUTOFF) if dated else client.fetch([URL])).pages)


class FetchedPageEvidenceTests(unittest.TestCase):
    def test_every_new_field_is_parsed(self) -> None:
        (p,) = read(
            page(
                saved_at=SAVED,
                saved_basis="revision",
                saved_precision="second",
                copy_ref="rev-1234",
                published="2026-02-20T00:00:00Z",
                date_evidence="published_before",
                attribution={"licence": "CC BY-SA 4.0", "url": URL, "revision_url": URL + "?rev=1"},
            )
        )
        self.assertEqual(p.saved_at, dt.datetime(2026, 2, 27, 10, 30, tzinfo=dt.UTC))
        self.assertEqual(p.saved_basis, "revision")
        self.assertEqual(p.saved_precision, "second")
        self.assertEqual(p.copy_ref, "rev-1234")
        self.assertEqual(p.published, dt.datetime(2026, 2, 20, tzinfo=dt.UTC))
        self.assertIs(p.date_evidence, DateEvidence.PUBLISHED_BEFORE)
        self.assertEqual(
            dict(p.attribution or {}),
            {"licence": "CC BY-SA 4.0", "url": URL, "revision_url": URL + "?rev=1"},
        )
        self.assertIsNone(p.tried)

    def test_the_attribution_is_read_only(self) -> None:
        (p,) = read(page(attribution={"licence": "CC BY-SA 4.0"}))
        assert p.attribution is not None
        with self.assertRaises(TypeError):
            p.attribution["licence"] = "other"  # type: ignore[index]

    def test_the_attribution_can_be_hashed_pickled_and_copied(self) -> None:
        (p,) = read(page(attribution={"licence": "CC BY-SA 4.0", "url": URL}))
        assert p.attribution is not None
        self.assertIsInstance(hash(p), int)
        self.assertEqual(hash(p.attribution), hash(pickle.loads(pickle.dumps(p.attribution))))
        for copy in (pickle.loads(pickle.dumps(p)), copy_module.deepcopy(p), copy_module.copy(p)):
            self.assertEqual(copy, p)
            self.assertEqual(hash(copy), hash(p))
            self.assertEqual(dict(copy.attribution or {}), {"licence": "CC BY-SA 4.0", "url": URL})
        self.assertEqual(dataclasses.asdict(p)["attribution"], {"licence": "CC BY-SA 4.0", "url": URL})
        self.assertEqual(type(dataclasses.asdict(p)["attribution"]).__mro__[1], dict)
        self.assertEqual(
            json.loads(json.dumps(dataclasses.asdict(p)["attribution"])), {"licence": "CC BY-SA 4.0", "url": URL}
        )
        self.assertEqual(p.attribution["licence"], "CC BY-SA 4.0")
        self.assertEqual(len(p.attribution), 2)
        self.assertEqual(p.attribution, {"licence": "CC BY-SA 4.0", "url": URL})
        with self.assertRaises(KeyError):
            p.attribution["other"]

    def test_the_attribution_is_equal_and_hashes_the_same_in_any_order(self) -> None:
        (a,) = read(page(attribution={"licence": "CC BY-SA 4.0", "url": URL}))
        (b,) = read(page(attribution={"url": URL, "licence": "CC BY-SA 4.0"}))
        self.assertEqual(a.attribution, b.attribution)
        self.assertEqual(hash(a.attribution), hash(b.attribution))
        self.assertEqual(a, b)
        self.assertEqual(hash(a), hash(b))

    def test_absent_fields_are_none(self) -> None:
        (p,) = read(page())
        for name in ("saved_at", "saved_basis", "saved_precision", "copy_ref", "published", "date_evidence", "attribution", "tried"):
            self.assertIsNone(getattr(p, name), name)

    def test_an_unknown_provider_and_an_unknown_reason_pass_through(self) -> None:
        ok_page, failed = read(
            page(provider="a-provider-not-yet-known", saved_basis="a_new_basis", saved_precision="a_new_precision"),
            page(status="failed", provider=None, content=None, reason="a_reason_not_yet_known"),
        )
        self.assertEqual(ok_page.provider, "a-provider-not-yet-known")
        self.assertEqual(ok_page.saved_basis, "a_new_basis")
        self.assertEqual(ok_page.saved_precision, "a_new_precision")
        self.assertEqual(failed.reason, "a_reason_not_yet_known")

    def test_a_failed_page_lists_what_was_tried(self) -> None:
        (p,) = read(
            page(
                status="failed",
                provider=None,
                content=None,
                reason="no_provider_for_use",
                tried=[{"provider": "wikipedia", "outcome": "not_found"}, {"provider": "a-new-one", "outcome": "a_new_outcome"}],
            )
        )
        self.assertEqual(p.reason, "no_provider_for_use")
        self.assertEqual(p.tried, (("wikipedia", "not_found"), ("a-new-one", "a_new_outcome")))

    def test_malformed_values_become_none_and_do_not_raise(self) -> None:
        (p,) = read(
            page(saved_at="yesterday", saved_basis=3, saved_precision=[], copy_ref={}, published="soon", attribution="CC", tried="x"),
            dated=False,
        )
        for name in ("saved_at", "saved_basis", "saved_precision", "copy_ref", "published", "attribution", "tried"):
            self.assertIsNone(getattr(p, name), name)

    def test_a_malformed_tried_entry_is_skipped(self) -> None:
        (p,) = read(page(status="failed", tried=[{"provider": "a", "outcome": "b"}, {"provider": "c"}, "d", 4]))
        self.assertEqual(p.tried, (("a", "b"),))

    def test_an_unknown_date_evidence_is_an_unexpected_response(self) -> None:
        with self.assertRaises(UnexpectedResponse):
            read(page(date_evidence="a_new_kind"))


class UseAndCitationTests(unittest.TestCase):
    def test_the_response_use_is_kept_on_both_results(self) -> None:
        transport = FakeTransport(ok(search_body() | {"use": "serving"}), ok(fetch_body() | {"use": "evaluation"}))
        client = make_client(transport, FakeSleep())
        self.assertEqual(client.search("example query", as_of=CUTOFF).use, "serving")
        self.assertEqual(client.fetch([URL], as_of=CUTOFF).use, "evaluation")

    def test_an_answer_without_use_has_none(self) -> None:
        transport = FakeTransport(ok(search_body()), ok(fetch_body()))
        client = make_client(transport, FakeSleep())
        self.assertIsNone(client.search("example query", as_of=CUTOFF).use)
        self.assertIsNone(client.fetch([URL], as_of=CUTOFF).use)

    def test_a_citation_has_saved_at(self) -> None:
        cits = [citation(), citation(url=URL + "2") | {"saved_at": SAVED}, citation(url=URL + "3") | {"saved_at": "soon"}]
        transport = FakeTransport(ok(search_body(as_of=None, candidates=[candidate(cits, provider="a-provider-not-yet-known")])))
        result = make_client(transport, FakeSleep()).search("example query")
        got = result.candidates[0].citations
        self.assertIsNone(got[0].saved_at)
        self.assertEqual(got[1].saved_at, dt.datetime(2026, 2, 27, 10, 30, tzinfo=dt.UTC))
        self.assertIsNone(got[2].saved_at)
        self.assertEqual(result.candidates[0].provider, "a-provider-not-yet-known")


if __name__ == "__main__":
    unittest.main()
