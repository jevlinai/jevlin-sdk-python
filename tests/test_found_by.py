"""`MergedPage.found_by`: the engines that found each merged page, read leniently from the wire."""
import asyncio
import copy
import dataclasses
import pickle
import unittest
from typing import Any

import jevlin
from jevlin import FoundBy, MergedPage, UnexpectedResponse
from tests.fakes import FakeTransport, make_client, merged_entry, ok, search_body
from tests.tool_fixtures import async_client


def entry(found_by: object = None, *, absent: bool = False) -> dict[str, object]:
    m = merged_entry()
    if not absent:
        m["found_by"] = found_by
    return m


def found(value: object) -> tuple[FoundBy, ...]:
    return MergedPage.from_wire(entry(value)).found_by


LISTINGS: list[dict[str, Any]] = [
    {"provider": "brave", "rank": 2},
    {"provider": "exa", "rank": 1},
    {"provider": "exa", "rank": 2, "form": 1},
]
PARSED = (FoundBy("brave", 2), FoundBy("exa", 1), FoundBy("exa", 2, 1))


class FromWireTests(unittest.TestCase):
    def test_every_listing_is_read_in_order_with_its_rank_and_form(self) -> None:
        self.assertEqual(found(LISTINGS), PARSED)
        self.assertEqual(
            [(f.provider, f.rank, f.form) for f in found(LISTINGS)], [("brave", 2, None), ("exa", 1, None), ("exa", 2, 1)]
        )

    def test_absent_null_or_not_a_list_is_empty(self) -> None:
        self.assertEqual(MergedPage.from_wire(entry(absent=True)).found_by, ())
        values: tuple[object, ...] = (None, {"provider": "exa", "rank": 1}, "exa", 1, True, [])
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(found(value), ())

    def test_an_entry_that_is_not_an_object_or_has_no_provider_is_skipped(self) -> None:
        for bad in (
            "exa",
            ["exa", 1],
            None,
            7,
            {"rank": 1},
            {"provider": "", "rank": 1},
            {"provider": None, "rank": 1},
            {"provider": 3, "rank": 1},
            {"provider": ["exa"], "rank": 1},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(found([bad, {"provider": "exa", "rank": 1}]), (FoundBy("exa", 1),))

    def test_a_rank_or_form_that_is_not_an_int_of_at_least_1_is_none(self) -> None:
        for bad in (True, False, 0, -1, -3, 1.0, 2.5, "1", None, [1], {"n": 1}):
            with self.subTest(bad=bad):
                self.assertEqual(found([{"provider": "exa", "rank": bad}]), (FoundBy("exa", None),))
                self.assertEqual(found([{"provider": "exa", "rank": 4, "form": bad}]), (FoundBy("exa", 4, None),))
        self.assertEqual(found([{"provider": "exa"}]), (FoundBy("exa", None, None),))
        self.assertEqual(found([{"provider": "exa", "rank": 1, "form": 4}]), (FoundBy("exa", 1, 4),))

    def test_a_malformed_found_by_never_raises_and_leaves_the_page_whole(self) -> None:
        page = MergedPage.from_wire(entry([{"provider": "exa", "rank": True, "form": "x"}, 5, {}]))
        self.assertEqual(page.url, "https://example.com/a")
        self.assertEqual(page.source_id, "s_" + "0" * 32)
        self.assertEqual(page.found_by, (FoundBy("exa", None, None),))
        with self.assertRaises(UnexpectedResponse):
            MergedPage.from_wire({"found_by": LISTINGS})  # a page with no url is still refused

    def test_found_by_is_the_last_field_so_positional_construction_still_works(self) -> None:
        names = [f.name for f in dataclasses.fields(MergedPage)]
        self.assertEqual(names[-1], "found_by")
        page = MergedPage("https://example.com/a", "Example title 1", "", None, None, None, None)
        self.assertEqual(page.found_by, ())
        self.assertEqual([f.name for f in dataclasses.fields(FoundBy)], ["provider", "rank", "form"])

    def test_a_listing_is_frozen_hashable_and_copies(self) -> None:
        page = MergedPage.from_wire(entry(LISTINGS))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            page.found_by[0].rank = 9  # type: ignore[misc]
        self.assertEqual(hash(page), hash(MergedPage.from_wire(entry(LISTINGS))))
        self.assertEqual(pickle.loads(pickle.dumps(page)), page)
        self.assertEqual(copy.deepcopy(page), page)

    def test_found_by_is_exported(self) -> None:
        self.assertIn("FoundBy", jevlin.__all__)
        self.assertIs(jevlin.FoundBy, FoundBy)


class ThroughTheClientTests(unittest.TestCase):
    def body(self) -> dict[str, object]:
        return search_body(as_of=None, merged=[entry(LISTINGS), entry(absent=True)])

    def test_a_merged_search_carries_found_by(self) -> None:
        transport = FakeTransport(ok(self.body()))
        result = make_client(transport).search("example query", view="merged")
        self.assertEqual(transport.calls[0].json()["view"], "merged")
        self.assertEqual([page.found_by for page in result.merged], [PARSED, ()])

    def test_an_async_merged_search_carries_found_by(self) -> None:
        async def go() -> jevlin.SearchResult:
            async with async_client(FakeTransport(ok(self.body()))) as client:
                return await client.search("example query", view="merged")

        result = asyncio.run(go())
        self.assertEqual([page.found_by for page in result.merged], [PARSED, ()])


if __name__ == "__main__":
    unittest.main()
