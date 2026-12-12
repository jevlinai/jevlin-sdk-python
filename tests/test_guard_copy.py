"""A DatedGuard can be copied and pickled; an unpickled one is rebuilt through the constructor."""
import copy
import datetime as dt
import pickle
import unittest
from typing import Any

from jevlin import DatedGuard, SnapshotGuardError
from jevlin.guard import FETCH_PATH, SEARCH_PATH, _rebuild_guard
from tests.fakes import CUTOFF, candidate, citation, fetch_body, search_body

SEARCH_REQUEST: dict[str, object] = {"query": "example query", "as_of": CUTOFF}
FETCH_REQUEST: dict[str, object] = {"url": "https://example.com/a", "as_of": CUTOFF}

GUARDS: list[DatedGuard] = [
    DatedGuard(CUTOFF),
    DatedGuard(CUTOFF, pinned=True),
    DatedGuard(CUTOFF, allowed_providers=set()),
    DatedGuard(CUTOFF, allowed_providers={"perplexity-search", "other"}, read_providers={"perplexity"}),
    DatedGuard(CUTOFF, read_providers=set()),
    DatedGuard("2026-03-01T05:30:00+05:30"),
]


def outcome(guard: DatedGuard, path: str, body: dict[str, object], request: dict[str, object]) -> bool:
    try:
        guard.check_response(path, body, request)
    except SnapshotGuardError:
        return False
    return True


def verdicts(guard: DatedGuard) -> list[bool]:
    late = search_body(candidates=[candidate([citation(published="2026-03-02T00:00:00Z")])])
    outside = search_body(candidates=[candidate(provider="provider-z")])
    return [
        outcome(guard, SEARCH_PATH, search_body(), SEARCH_REQUEST),
        outcome(guard, SEARCH_PATH, late, SEARCH_REQUEST),
        outcome(guard, SEARCH_PATH, outside, SEARCH_REQUEST),
        outcome(guard, FETCH_PATH, fetch_body(), FETCH_REQUEST),
    ]


class Shape:
    """Pickles as a call to the rebuild function with whatever arguments it is given."""

    def __init__(self, as_of: Any) -> None:
        self.as_of = as_of

    def __reduce__(self) -> Any:
        return (_rebuild_guard, (self.as_of, False, None, None))


class CopyTests(unittest.TestCase):
    def test_copy_and_deepcopy_return_the_same_object(self) -> None:
        for guard in GUARDS:
            self.assertIs(copy.copy(guard), guard)
            self.assertIs(copy.deepcopy(guard), guard)

    def test_a_guard_inside_a_deep_copied_container_is_the_same_object(self) -> None:
        guard = GUARDS[3]
        box: dict[str, Any] = {"guards": [guard, (guard,)]}
        twin = copy.deepcopy(box)
        self.assertIsNot(twin, box)
        self.assertIs(twin["guards"][0], guard)
        self.assertIs(twin["guards"][1][0], guard)


class PickleTests(unittest.TestCase):
    def test_a_round_trip_at_every_protocol_keeps_the_guard(self) -> None:
        for guard in GUARDS:
            for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
                with self.subTest(guard=repr(guard), protocol=protocol):
                    back = pickle.loads(pickle.dumps(guard, protocol))
                    self.assertIsInstance(back, DatedGuard)
                    self.assertEqual(back.cutoff, guard.cutoff)
                    self.assertEqual(back.pinned, guard.pinned)
                    self.assertEqual(repr(back), repr(guard))
                    self.assertEqual(back._allowed, guard._allowed)
                    self.assertEqual(back._read, guard._read)
                    self.assertEqual(back._day, guard._day)
                    self.assertEqual(verdicts(back), verdicts(guard))

    def test_the_fixtures_tell_the_guards_apart(self) -> None:
        self.assertEqual(verdicts(GUARDS[0]), [True, False, True, True])
        self.assertEqual(verdicts(GUARDS[3]), [True, False, False, True])
        self.assertEqual(verdicts(GUARDS[4]), [True, False, True, False])

    def test_the_pickle_is_stable_for_a_set_of_providers(self) -> None:
        a = DatedGuard(CUTOFF, allowed_providers=["x", "y", "z"])
        b = DatedGuard(CUTOFF, allowed_providers=["z", "y", "x"])
        self.assertEqual(pickle.dumps(a), pickle.dumps(b))

    def test_the_derived_day_is_not_pickled(self) -> None:
        self.assertEqual(GUARDS[0].__reduce__()[1], (GUARDS[0].cutoff, False, None, None))

    def test_the_rebuild_goes_through_init(self) -> None:
        good = pickle.dumps(Shape(dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)))
        self.assertEqual(pickle.loads(good).cutoff, GUARDS[0].cutoff)
        for bad in (dt.datetime(2026, 3, 1), "not a time", 5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):  # the constructor's own cutoff check
                    pickle.loads(pickle.dumps(Shape(bad)))

    def test_an_unpickled_guard_is_read_only(self) -> None:
        for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
            back = pickle.loads(pickle.dumps(GUARDS[3], protocol))
            with self.assertRaises(AttributeError):
                back._cutoff = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)
            with self.assertRaises(AttributeError):
                back.extra = 1
            with self.assertRaises(AttributeError):
                del back._pinned
            with self.assertRaises(TypeError):
                back.__init__(CUTOFF)


if __name__ == "__main__":
    unittest.main()
