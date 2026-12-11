"""The `use` request field on a dated search and a dated read."""
import unittest

from jevlin import DatedGuard, SnapshotGuardError
from jevlin.guard import FETCH_FIELDS, SEARCH_FIELDS
from tests.fakes import CUTOFF, FakeSleep, FakeTransport, fetch_body, make_client, ok, search_body

USES = ("training", "evaluation", "serving")


class UseRequestTests(unittest.TestCase):
    def test_each_use_is_sent_on_a_dated_search_and_a_dated_read(self) -> None:
        for use in USES:
            with self.subTest(use=use):
                transport = FakeTransport(ok(search_body() | {"use": use}), ok(fetch_body() | {"use": use}))
                client = make_client(transport, FakeSleep())
                client.search("example query", as_of=CUTOFF, use=use)
                client.fetch(["https://example.com/a"], as_of=CUTOFF, use=use)
                self.assertEqual(transport.calls[0].json()["use"], use)
                self.assertEqual(transport.calls[1].json()["use"], use)

    def test_the_guard_allows_the_field_on_both_routes(self) -> None:
        self.assertIn("use", SEARCH_FIELDS)
        self.assertIn("use", FETCH_FIELDS)
        guard = DatedGuard(CUTOFF)
        guard.check_request("POST", "/v1/search", {"query": "q", "as_of": CUTOFF, "use": "training"})
        guard.check_request("POST", "/v1/fetch", {"pages": ["https://example.com/a"], "as_of": CUTOFF, "use": "serving"})

    def test_a_value_outside_the_three_is_a_value_error_and_nothing_is_sent(self) -> None:
        for bad in ("Training", "", "train", "all", 1, ["training"], b"training"):
            with self.subTest(bad=bad):
                transport = FakeTransport(ok(search_body()))
                client = make_client(transport, FakeSleep())
                with self.assertRaises(ValueError):
                    client.search("example query", as_of=CUTOFF, use=bad)  # type: ignore[arg-type]
                with self.assertRaises(ValueError):
                    client.fetch(["https://example.com/a"], as_of=CUTOFF, use=bad)  # type: ignore[arg-type]
                self.assertEqual(transport.calls, [])

    def test_a_live_call_with_use_is_a_value_error_and_nothing_is_sent(self) -> None:
        transport = FakeTransport(ok(search_body(as_of=None)), ok(fetch_body(as_of=None)))
        client = make_client(transport, FakeSleep())
        with self.assertRaises(ValueError):
            client.search("example query", use="training")
        with self.assertRaises(ValueError):
            client.fetch(["https://example.com/a"], use="evaluation")
        self.assertEqual(transport.calls, [])

    def test_a_guard_alone_makes_the_call_dated(self) -> None:
        transport = FakeTransport(ok(search_body() | {"use": "serving"}))
        make_client(transport, FakeSleep()).search("example query", guard=DatedGuard(CUTOFF), use="serving")
        self.assertEqual(transport.calls[0].json()["use"], "serving")

    def test_a_pinned_client_may_declare_use(self) -> None:
        transport = FakeTransport(ok(fetch_body() | {"use": "evaluation"}))
        client = make_client(transport, FakeSleep(), pinned_as_of=CUTOFF)
        client.fetch(["https://example.com/a"], use="evaluation")
        body = transport.calls[0].json()
        self.assertEqual(body["use"], "evaluation")
        self.assertNotIn("as_of", body)

    def test_without_use_the_body_is_what_it_was(self) -> None:
        transport = FakeTransport(ok(search_body()), ok(fetch_body()))
        client = make_client(transport, FakeSleep())
        client.search("example query", as_of=CUTOFF)
        client.fetch(["https://example.com/a"], as_of=CUTOFF)
        self.assertEqual(transport.calls[0].json(), {"query": "example query", "as_of": CUTOFF})
        self.assertEqual(transport.calls[1].json(), {"pages": [{"url": "https://example.com/a"}], "as_of": CUTOFF})


class UseEchoTests(unittest.TestCase):
    def search(self, sent: str | None, reply: dict[str, object]) -> None:
        transport = FakeTransport(ok(reply))
        make_client(transport, FakeSleep()).search("example query", as_of=CUTOFF, use=sent)

    def read(self, sent: str | None, reply: dict[str, object]) -> None:
        transport = FakeTransport(ok(reply))
        make_client(transport, FakeSleep()).fetch(["https://example.com/a"], as_of=CUTOFF, use=sent)

    def test_a_matching_echo_is_accepted(self) -> None:
        self.search("evaluation", search_body() | {"use": "evaluation"})
        self.read("evaluation", fetch_body() | {"use": "evaluation"})

    def test_another_use_is_refused_with_a_fixed_message(self) -> None:
        for call, reply in ((self.search, search_body()), (self.read, fetch_body())):
            with self.subTest(call=call.__name__):
                with self.assertRaises(SnapshotGuardError) as caught:
                    call("evaluation", reply | {"use": "training"})
                self.assertTrue(str(caught.exception).endswith("stopped: the response was served for another use"))

    def test_an_absent_or_malformed_echo_is_refused(self) -> None:
        for call, reply in ((self.search, search_body()), (self.read, fetch_body())):
            for echo in ({}, {"use": None}, {"use": 3}, {"use": ["serving"]}, {"use": "Serving"}):
                with self.subTest(call=call.__name__, echo=echo):
                    with self.assertRaises(SnapshotGuardError):
                        call("serving", reply | echo)

    def test_a_call_without_use_does_not_check_the_echo(self) -> None:
        self.search(None, search_body() | {"use": "training"})
        self.read(None, fetch_body())


if __name__ == "__main__":
    unittest.main()
