"""RolloutTag (question_id and rollout_id required, group_id optional, each 1-128 of
[A-Za-z0-9._:-])."""
import dataclasses
import unittest

from jevlin.rl import RolloutTag
from tests.fakes import FakeTransport, make_client, ok, search_body

VALID = ["a", "A" * 128, "z" * 128, "0" * 128, "." * 128, "_" * 128, ":" * 128, "-" * 128, "x.y:z-1_2"]
INVALID: list[object] = ["", "a" * 129, "a b", "a/b", "é", "a\nb", "a\tb", None, 5, b"ab"]


class RolloutTagTests(unittest.TestCase):
    def test_valid_ids(self) -> None:
        for value in VALID:
            with self.subTest(value=value[:12]):
                tag = RolloutTag(value, value, value)
                self.assertEqual(tag.to_wire(), {"question_id": value, "rollout_id": value, "group_id": value})

    def test_invalid_ids_are_value_errors(self) -> None:
        for value in INVALID:
            for field in ("question_id", "rollout_id", "group_id"):
                if value is None and field == "group_id":
                    continue  # group_id is optional
                with self.subTest(value=repr(value)[:12], field=field):
                    args = {"question_id": "q1", "rollout_id": "r1", "group_id": "g1", field: value}
                    with self.assertRaises(ValueError) as cm:
                        RolloutTag(**args)  # type: ignore[arg-type]
                    self.assertIn(field, str(cm.exception))

    def test_group_id_is_optional_and_omitted_from_the_wire(self) -> None:
        tag = RolloutTag("q1", "r1")
        self.assertIsNone(tag.group_id)
        self.assertEqual(tag.to_wire(), {"question_id": "q1", "rollout_id": "r1"})
        with self.assertRaises(dataclasses.FrozenInstanceError):
            tag.group_id = "g"  # type: ignore[misc]

    def test_the_client_takes_to_wire_and_sends_it_exactly(self) -> None:
        for tag in (RolloutTag("q1", "r1"), RolloutTag("q1", "r1", "g.1")):
            with self.subTest(tag=tag):
                transport = FakeTransport(ok(search_body(as_of=None)))
                make_client(transport).search("q", rollout=tag.to_wire())
                self.assertEqual(transport.calls[0].json()["rollout"], tag.to_wire())

    def test_the_client_refuses_other_shapes(self) -> None:
        wire = RolloutTag("q1", "r1", "g1").to_wire()
        bad = [{**wire, "extra": "x"}, {"question_id": "q1", "group_id": "g1"}, {**wire, "rollout_id": "a/b"}]
        for rollout in bad:
            with self.subTest(rollout=rollout):
                transport = FakeTransport(ok(search_body(as_of=None)))
                with self.assertRaises(ValueError):
                    make_client(transport).search("q", rollout=rollout)
                self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
