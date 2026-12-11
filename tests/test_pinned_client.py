"""Using a pinned run key: `Client(pinned_as_of=...)`, the `source` check on a search sent without as_of, a
pinned read, and the tag for a run key's group."""
import unittest
from collections.abc import Callable
from typing import Any

from jevlin import AuthError, Client, HttpResponse, RequestRefused, Secret, SnapshotGuardError
from jevlin.rl import RolloutTag
from jevlin.run_keys import parse_run_key
from tests.fakes import BASE_URL, CUTOFF, FakeSleep, FakeTransport, fetch_body, ok, search_body
from tests.run_key_fixtures import MINTED, error, run_key_entry

OTHER = "2026-03-05T00:00:00Z"


def pinned(*responses: HttpResponse) -> tuple[Client, FakeTransport]:
    """A client holding a run key pinned to CUTOFF (a search or read with no as_of uses the key's)."""
    transport = FakeTransport(*responses)
    return Client(BASE_URL, Secret(MINTED), transport=transport, sleep=FakeSleep(), pinned_as_of=CUTOFF), transport


class PinnedSearchTests(unittest.TestCase):
    def test_a_search_with_no_as_of_is_the_keys(self) -> None:
        client, transport = pinned(ok(search_body(source="key")))
        result = client.search("q")
        self.assertEqual(transport.calls[0].json(), {"query": "q"})
        self.assertIsNotNone(result.filters_applied)
        assert result.filters_applied is not None
        self.assertEqual(result.filters_applied.source, "key")

    def test_a_response_that_lacks_source_key_is_stopped(self) -> None:
        rows: list[tuple[str, dict[str, object]]] = [
            ("no source", search_body()),
            ("source request", search_body(source="request")),
            ("source in capitals", search_body(source="KEY")),
        ]
        for name, body in rows:
            with self.subTest(name):
                client, transport = pinned(ok(body))
                with self.assertRaises(SnapshotGuardError) as cm:
                    client.search("q")
                self.assertIn("source is not key", str(cm.exception))
                self.assertEqual(len(transport.calls), 1)

    def test_a_response_at_another_cutoff_is_stopped(self) -> None:
        client, _ = pinned(ok(search_body(as_of=OTHER, source="key")))
        with self.assertRaises(SnapshotGuardError):
            client.search("q")

    def test_the_cutoff_in_another_offset_is_sent_as_utc_z_and_source_is_not_checked(self) -> None:
        # source is absent when the request sent as_of
        client, transport = pinned(ok(search_body()))
        client.search("q", as_of="2026-03-01T01:00:00+01:00")
        self.assertEqual(transport.calls[0].json(), {"query": "q", "as_of": CUTOFF})

    def test_another_as_of_is_refused_before_sending(self) -> None:
        # refused with a ValueError before anything is sent (not a SnapshotGuardError: there is no answer yet)
        client, transport = pinned(ok(search_body(source="key")))
        with self.assertRaises(ValueError):
            client.search("q", as_of=OTHER)
        self.assertEqual(transport.calls, [])

    def test_undated_drop_without_as_of_is_sent(self) -> None:
        # undated may be sent with a pinned key; its own cutoff counts
        client, transport = pinned(ok(search_body(source="key")))
        client.search("q", undated="drop")
        self.assertEqual(transport.calls[0].json(), {"query": "q", "undated": "drop"})

    def test_the_pinned_refusals_keep_their_codes(self) -> None:
        rows: list[tuple[int, str, type[Exception]]] = [
            (403, "pinned_key_dated_only", AuthError),
            (400, "as_of_pinned", RequestRefused),
            (400, "run_tag_pinned", RequestRefused),
        ]
        for status_code, code, cls in rows:
            with self.subTest(code=code):
                client, transport = pinned(error(status_code, code), error(status_code, code))
                with self.assertRaises(cls) as cm:
                    client.search("q")
                exc: Any = cm.exception
                self.assertEqual((exc.status, exc.code), (status_code, code))
                self.assertEqual(len(transport.calls), 1)


class PinnedReadTests(unittest.TestCase):
    def test_a_pinned_read_is_checked_by_its_top_level_echo(self) -> None:
        # a read has no filters_applied; the cutoff it was served at is echoed in its top-level as_of
        body = fetch_body()
        self.assertNotIn("filters_applied", body)
        client, transport = pinned(ok(body))
        result = client.fetch(["https://example.com/a"])
        self.assertNotIn("as_of", transport.calls[0].json())
        self.assertEqual(len(result.pages), 1)
        for name, echo in (("another cutoff", fetch_body(as_of=OTHER)), ("no echo", fetch_body(as_of=None))):
            with self.subTest(name):
                client, _ = pinned(ok(echo))
                with self.assertRaises(SnapshotGuardError):
                    client.fetch(["https://example.com/a"])


class RunKeyTagTests(unittest.TestCase):
    def test_a_tag_for_a_run_key_carries_its_group(self) -> None:
        info = parse_run_key(run_key_entry(group_id="step-412"), status=200, request_id=None)
        self.assertEqual(RolloutTag.for_run_key(info, "q1", "r1"), RolloutTag("q1", "r1", "step-412"))
        no_group = run_key_entry()
        del no_group["group_id"]
        info = parse_run_key(no_group, status=200, request_id=None)
        tag = RolloutTag.for_run_key(info, "q1", "r1")
        self.assertIsNone(tag.group_id)
        self.assertEqual(tag.to_wire(), {"question_id": "q1", "rollout_id": "r1"})

    def test_the_tag_reaches_the_body_exactly(self) -> None:
        info = parse_run_key(run_key_entry(group_id="step-412"), status=200, request_id=None)
        calls: list[Callable[[Client, dict[str, str]], object]] = [
            lambda c, tag: c.search("q", rollout=tag),
            lambda c, tag: c.fetch(["https://example.com/a"], rollout=tag),
        ]
        for i, call in enumerate(calls):
            with self.subTest(route=("search", "fetch")[i]):
                client, transport = pinned(ok(search_body(source="key") if i == 0 else fetch_body()))
                call(client, RolloutTag.for_run_key(info, "q1", "r1").to_wire())
                self.assertEqual(transport.calls[0].json()["rollout"], {"question_id": "q1", "rollout_id": "r1", "group_id": "step-412"})


if __name__ == "__main__":
    unittest.main()
