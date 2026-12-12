"""The key routes in the client's `_send`: recognised by path, no limiter, no gate, no guard, no
`kind`; 201 only on a mint. Also the run-key routes' User-Agent, and the core's independence from the rl helpers."""
import ast
import json
import pathlib
import re
import unittest
from collections.abc import Callable

from jevlin import Client, DatedGuard, Secret, UnexpectedResponse, UrllibTransport, __version__
from jevlin.rl import AccountLimiter, RunBudget
from tests.fakes import CUTOFF, FakeOpener, FakeTransport, RecorderLimiter, json_response, make_client, ok, search_body
from tests.run_key_fixtures import (
    MINT_ARGS,
    MINTING,
    RUN_KEY_ID,
    created,
    created_body,
    listing,
    mint_client,
    respond,
    revoked,
    run_key_entry,
)

SRC = pathlib.Path(__file__).resolve().parent.parent / "src" / "jevlin"
RUN_KEYS_GUIDE = (SRC.parent.parent / "docs" / "run-keys.md").read_text(encoding="utf-8")


class KeyRouteTests(unittest.TestCase):
    def test_the_key_routes_spend_nothing_no_gate_no_slot(self) -> None:
        budget = RunBudget(max_searches=0, max_reads=0)  # any gate call would raise CallCapReached
        limiter = RecorderLimiter()
        transport = FakeTransport(created(), listing(run_key_entry()), revoked())
        client = mint_client(transport, gate=budget, limiter=limiter)
        client.run_keys.mint(**MINT_ARGS, return_secret=True)
        client.run_keys.list()
        client.run_keys.revoke(RUN_KEY_ID)
        self.assertEqual([c.method for c in transport.calls], ["POST", "GET", "DELETE"])
        self.assertEqual(limiter.events, [])
        usage = budget.snapshot()
        self.assertEqual((usage.searches, usage.reads, usage.in_flight_searches, usage.in_flight_reads), (0, 0, 0, 0))
        # the same budget still stops a search: the gate is there, the key routes just never reach it
        with self.assertRaises(Exception) as cm:
            client.search("q")
        self.assertEqual(type(cm.exception).__name__, "CallCapReached")
        self.assertEqual(len(transport.calls), 3)

    def test_kind_on_a_key_route_is_a_value_error(self) -> None:
        rows: list[tuple[str, str, str]] = [
            ("POST", "/v1/run-keys", "search"),
            ("GET", "/v1/run-keys", "read"),
            ("DELETE", "/v1/run-keys/rk1", "search"),
        ]
        for method, path, kind in rows:
            with self.subTest(method=method, kind=kind):
                transport = FakeTransport(ok({}))
                with self.assertRaises(ValueError):
                    make_client(transport)._send(method, path, {"as_of": CUTOFF} if method == "POST" else None, kind=kind)
                self.assertEqual(transport.calls, [])

    def test_other_methods_on_a_key_route_are_value_errors(self) -> None:
        rows = [("PUT", "/v1/run-keys"), ("DELETE", "/v1/run-keys"), ("PATCH", "/v1/run-keys"), ("GET", "/v1/run-keys/rk1"), ("POST", "/v1/run-keys/rk1"), ("PUT", "/v1/run-keys/rk1")]
        for method, path in rows:
            with self.subTest(method=method, path=path):
                transport = FakeTransport(ok({}))
                with self.assertRaises(ValueError):
                    make_client(transport)._send(method, path, None)
                self.assertEqual(transport.calls, [])

    def test_a_guard_on_a_key_route_is_a_value_error(self) -> None:
        transport = FakeTransport(ok({}))
        with self.assertRaises(ValueError):
            make_client(transport)._send("GET", "/v1/run-keys", None, guard=DatedGuard(CUTOFF))
        self.assertEqual(transport.calls, [])

    def test_a_path_that_only_looks_like_a_key_route_is_refused(self) -> None:
        for path in ("/v1/run-keys/a/b", "/v1/run-keysx", "/v1/run-keys/" + "x" * 401, "/v1/run-keys/a b", "/V1/run-keys"):
            with self.subTest(path=path[:30]):
                transport = FakeTransport(ok({}))
                with self.assertRaises(ValueError):
                    make_client(transport)._send("GET", path, None)
                self.assertEqual(transport.calls, [])

    def test_a_dot_or_escaped_segment_is_refused_whatever_the_kind(self) -> None:
        # never sent, with or without a kind (which would otherwise send it through the gate)
        segments = [".", "..", "%2e", "%2E", "%2e%2e", "%2E%2e%2fsearch", "a%2fb", "a%2Fb", "%5c", "a%5Cb", "%2e%2e%2f"]
        for segment in segments:
            for method in ("GET", "DELETE", "POST"):
                for kind in (None, "search"):
                    with self.subTest(segment=segment, method=method, kind=kind):
                        transport = FakeTransport(ok({}))
                        with self.assertRaises(ValueError):
                            make_client(transport)._send(method, f"/v1/run-keys/{segment}", {"query": "q"}, kind=kind)
                        self.assertEqual(transport.calls, [])
        # an escape that decodes to none of them is still an id segment
        transport = FakeTransport(ok({"id": "a:b", "revoked": True}))
        make_client(transport)._send("DELETE", "/v1/run-keys/a%3Ab", None)
        self.assertEqual(len(transport.calls), 1)

    def test_a_body_on_a_key_route_get_or_delete_is_refused(self) -> None:
        for method, path in (("GET", "/v1/run-keys"), ("DELETE", "/v1/run-keys/rk1")):
            bodies: list[dict[str, object]] = [{}, {"query": "q", "as_of": "2026-03-01T00:00:00Z"}]
            for body in bodies:
                with self.subTest(method=method, body=body):
                    transport = FakeTransport(ok({}))
                    with self.assertRaises(ValueError):
                        make_client(transport)._send(method, path, body)
                    self.assertEqual(transport.calls, [])

    def test_201_is_success_only_on_a_mint(self) -> None:
        # a 201 on a search is unexpected
        transport = FakeTransport(respond(201, search_body(as_of=None)))
        with self.assertRaises(UnexpectedResponse) as cm:
            make_client(transport).search("q")
        self.assertEqual(cm.exception.status, 201)
        # a 200 (or a 204) on a mint is unexpected
        for status_code in (200, 202, 204):
            with self.subTest(status=status_code):
                transport = FakeTransport(respond(status_code, created_body()))
                with self.assertRaises(UnexpectedResponse) as cm:
                    mint_client(transport).run_keys.mint(**MINT_ARGS, return_secret=True)
                self.assertEqual(cm.exception.status, status_code)
                self.assertEqual(len(transport.calls), 1)
        # a 201 on a listing or a revocation is unexpected
        def list_keys(c: Client) -> object:
            return c.run_keys.list()

        def revoke_key(c: Client) -> object:
            return c.run_keys.revoke(RUN_KEY_ID)

        routes: list[tuple[str, Callable[[Client], object]]] = [("list", list_keys), ("revoke", revoke_key)]
        for name, call in routes:
            with self.subTest(name):
                with self.assertRaises(UnexpectedResponse):
                    call(mint_client(FakeTransport(respond(201, {"run_keys": [], "id": RUN_KEY_ID, "revoked": True}))))

    def test_success_201_is_only_for_the_mint_route(self) -> None:
        calls: list[tuple[str, str, dict[str, object] | None]] = [
            ("POST", "/v1/search", {"query": "q"}),
            ("GET", "/v1/run-keys", None),
            ("DELETE", "/v1/run-keys/rk1", None),
        ]
        for method, path, body in calls:
            with self.subTest(path=path, method=method):
                transport = FakeTransport(respond(201, {}))
                with self.assertRaises(ValueError):
                    make_client(transport)._send(method, path, body, success=201)
                self.assertEqual(transport.calls, [])
        for bad in (204, 299, 0):
            with self.subTest(success=bad):
                with self.assertRaises(ValueError):
                    make_client(FakeTransport(ok({})))._send("POST", "/v1/run-keys", {}, success=bad)


class RunKeyUserAgentTests(unittest.TestCase):
    def test_the_three_routes_carry_the_package_user_agent(self) -> None:
        opener = FakeOpener(
            json_response(created_body(), status=201),
            json_response({"run_keys": [run_key_entry()]}),
            json_response({"id": RUN_KEY_ID, "revoked": True}),
        )
        client = Client("https://api.jevlin.ai", Secret(MINTING), transport=UrllibTransport(opener=opener))
        client.run_keys.mint(**MINT_ARGS, return_secret=True)
        client.run_keys.list()
        client.run_keys.revoke(RUN_KEY_ID)
        seen = [(r.get_method(), r.full_url.split("api.jevlin.ai", 1)[1]) for r in opener.requests]
        self.assertEqual(seen, [("POST", "/v1/run-keys"), ("GET", "/v1/run-keys"), ("DELETE", f"/v1/run-keys/{RUN_KEY_ID}")])
        for req in opener.requests:
            with self.subTest(method=req.get_method()):
                self.assertEqual(req.get_header("User-agent"), f"jevlin-python/{__version__}")
        data = opener.requests[0].data
        assert isinstance(data, bytes)
        self.assertEqual(json.loads(data)["label"], "run 7")


def _imported_modules(path: pathlib.Path) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append("." * node.level + (node.module or ""))
            names += ["." * node.level + (node.module + "." if node.module else "") + a.name for a in node.names]
    return names


class IndependenceTests(unittest.TestCase):
    def test_the_core_never_imports_the_rl_helpers(self) -> None:
        core = [p for p in sorted(SRC.rglob("*.py")) if "rl" not in p.relative_to(SRC).parts]
        self.assertIn("client.py", [p.name for p in core])
        self.assertIn("run_keys.py", [p.name for p in core])
        for path in core:
            for name in _imported_modules(path):
                with self.subTest(path=path.name, name=name):
                    self.assertNotRegex(name, r"(^|\.)rl($|\.)")

    def test_the_import_scan_catches_what_it_should(self) -> None:
        check: Callable[[str], bool] = lambda name: re.search(r"(^|\.)rl($|\.)", name) is not None
        for name in ("jevlin.rl", ".rl", ".rl.limiter", "..rl", "jevlin.rl.budget"):
            self.assertTrue(check(name), name)
        for name in (".run_keys", "urllib.parse", ".retry", "jevlin.client"):
            self.assertFalse(check(name), name)

    def test_the_rl_package_exports_only_the_helpers(self) -> None:
        import jevlin.rl

        self.assertEqual(
            sorted(jevlin.rl.__all__),
            ["AccountLimiter", "BudgetUsage", "CallCapReached", "RolloutTag", "RunBudget", "SpendCapReached"],
        )
        for name in jevlin.rl.__all__:
            self.assertTrue(hasattr(jevlin.rl, name), name)

    def test_the_readme_has_the_run_key_and_limits_sections(self) -> None:
        for heading in ("# Run keys and `jevlin.rl`\n", "## Where run keys are available\n", "## Limits for a run: `jevlin.rl`\n"):
            self.assertIn(heading, RUN_KEYS_GUIDE)
        self.assertIn("serializes", RUN_KEYS_GUIDE)
        self.assertIn("404 unknown_route", RUN_KEYS_GUIDE)

    def test_the_readme_pins_the_worker_to_the_chosen_cutoff(self) -> None:
        # the pin comes from the run's choice (the as_of passed to mint), never from the 201's echo
        self.assertNotIn("pinned_as_of=minted.info.as_of", RUN_KEYS_GUIDE)
        self.assertIn("    as_of=cutoff,", RUN_KEYS_GUIDE)
        self.assertIn('pinned_as_of=cutoff)', RUN_KEYS_GUIDE)
        self.assertIn("RunKeyMismatch", RUN_KEYS_GUIDE)

    def test_the_limiter_numbers_in_the_readme_are_the_codes(self) -> None:
        from jevlin.rl import limiter

        m = re.search(r"`min_interval_s` \((\d+) to (\d+) s, (\d+) by default\)", RUN_KEYS_GUIDE)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual(
            (float(m.group(1)), float(m.group(2)), float(m.group(3))),
            (limiter.MIN_INTERVAL_S, limiter.MAX_INTERVAL_S, AccountLimiter().min_interval_s),
        )


if __name__ == "__main__":
    unittest.main()
