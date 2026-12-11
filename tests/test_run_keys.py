"""Run-key requests, parsing and errors, all through the fake transport (no deployment serves run keys
yet; every answer is hand-written from the service's documented behaviour, see run_key_fixtures)."""
import dataclasses
import datetime as dt
import json
import os
import time
import tempfile
import unittest
from collections.abc import Callable
from typing import Any

from jevlin import (
    AuthError,
    Client,
    JevlinError,
    KeyBudget,
    RequestRefused,
    RetryAfterTooLong,
    RunKeyInfo,
    RunKeyNotRevoked,
    Secret,
    ServerError,
    TransportError,
    UnexpectedResponse,
)
from jevlin.run_keys import parse_listing, parse_run_key
from tests.fakes import BASE_URL, CUTOFF, FakeSleep, FakeTransport, no_response
from tests.run_key_fixtures import (
    EXPIRES,
    LEAK_1,
    MAYBE_MINTED_ROWS,
    MINT_ARGS,
    MINT_ERROR_ROWS,
    MINT_REQUEST,
    MINTING,
    NOT_MINTED_ROWS,
    RUN_KEY_ID,
    RUN_KEYS_URL,
    created,
    echo_created,
    error,
    leaked,
    listing,
    mint_client,
    respond,
    revoked,
    run_key_entry,
)

PLUS_ONE = dt.timezone(dt.timedelta(hours=1))


def mint_args(**changes: Any) -> dict[str, Any]:
    args = dict(MINT_ARGS)
    args.update(changes)
    return args


class MintRequestTests(unittest.TestCase):
    def sent(self, **changes: Any) -> dict[str, Any]:
        transport = FakeTransport(echo_created)
        mint_client(transport).run_keys.mint(return_secret=True, **changes)
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual((call.method, call.url), ("POST", RUN_KEYS_URL))
        return call.json()

    def test_mint_sends_exactly_the_given_fields(self) -> None:
        base = {"as_of": "2026-03-01T00:00:00Z", "expires_at": "2026-12-21T00:00:00Z"}
        rows: list[tuple[str, dict[str, Any], dict[str, object]]] = [
            ("all fields", MINT_ARGS, MINT_REQUEST),
            ("only searches", {"as_of": CUTOFF, "expires_at": EXPIRES, "budget": {"searches": 2}}, {**base, "budget": {"searches": 2}}),
            ("only spend_micros=0", {"as_of": CUTOFF, "expires_at": EXPIRES, "budget": {"spend_micros": 0}}, {**base, "budget": {"spend_micros": 0}}),
            ("a KeyBudget", {"as_of": CUTOFF, "expires_at": EXPIRES, "budget": KeyBudget(reads=3)}, {**base, "budget": {"reads": 3}}),
            (
                "scopes read only",
                {"as_of": CUTOFF, "expires_at": EXPIRES, "budget": {"reads": 1}, "scopes": ("read",)},
                {**base, "budget": {"reads": 1}, "scopes": ["read"]},
            ),
            (
                "offsets are sent as UTC Z",
                {
                    "as_of": "2026-03-01T01:00:00+01:00",
                    "expires_at": dt.datetime(2026, 12, 21, 1, 0, 0, tzinfo=PLUS_ONE),
                    "budget": {"searches": 1},
                },
                {**base, "budget": {"searches": 1}},
            ),
            (
                "an expires_at string with an offset",
                {"as_of": dt.datetime(2026, 3, 1, tzinfo=dt.UTC), "expires_at": "2026-12-21T01:00:00+01:00", "budget": {"searches": 1}},
                {**base, "budget": {"searches": 1}},
            ),
            (
                "an expires_at fraction is cut, never rounded up",
                {"as_of": CUTOFF, "expires_at": dt.datetime(2026, 12, 21, 0, 0, 0, 999999, tzinfo=dt.UTC), "budget": {"searches": 1}},
                {**base, "budget": {"searches": 1}},
            ),
            ("an empty label is sent as given", {**MINT_ARGS, "label": ""}, {**MINT_REQUEST, "label": ""}),
        ]
        for name, args, expected in rows:
            with self.subTest(name):
                self.assertEqual(self.sent(**args), expected)

    def test_refused_rows_send_nothing_and_create_no_file(self) -> None:
        naive = dt.datetime(2026, 3, 1)
        rows: list[tuple[str, dict[str, Any]]] = [
            ("naive as_of", mint_args(as_of=naive)),
            ("as_of without a zone", mint_args(as_of="2026-03-01T00:00:00")),
            ("as_of with a fraction", mint_args(as_of="2026-03-01T00:00:00.5Z")),
            ("naive expires_at", mint_args(expires_at=dt.datetime(2026, 12, 21))),
            ("expires_at a date only", mint_args(expires_at="2026-12-21")),
            ("expires_at a number", mint_args(expires_at=1798243200)),
            ("budget empty", mint_args(budget={})),
            ("budget all None", mint_args(budget=KeyBudget())),
            ("searches=-1", mint_args(budget={"searches": -1})),
            ("searches=1.5", mint_args(budget={"searches": 1.5})),
            ("searches=True", mint_args(budget={"searches": True})),
            ("a KeyBudget with a float", mint_args(budget=KeyBudget(reads=2.0))),  # type: ignore[arg-type]
            ("an unknown budget field", mint_args(budget={"searches": 1, "pages": 1})),
            ("budget a list", mint_args(budget=[1])),
            ("scopes search and write", mint_args(scopes=("search", "write"))),
            ("scopes repeated", mint_args(scopes=("search", "search"))),
            ("scopes a string", mint_args(scopes="search")),
            ("scopes empty", mint_args(scopes=[])),
            ("group_id with a space", mint_args(group_id="a b")),
            ("group_id of 129", mint_args(group_id="g" * 129)),
            ("group_id empty", mint_args(group_id="")),
            ("label not a string", mint_args(label=7)),
        ]
        for name, args in rows:
            with self.subTest(name):
                with tempfile.TemporaryDirectory() as tmp:
                    path = os.path.join(tmp, "run.key")
                    transport = FakeTransport(created())
                    with self.assertRaises(ValueError):
                        mint_client(transport).run_keys.mint(secret_file=path, **args)
                    self.assertEqual(transport.calls, [])
                    self.assertFalse(os.path.lexists(path))

    def test_the_secret_needs_exactly_one_destination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "run.key")
            rows: list[tuple[str, dict[str, Any]]] = [
                ("neither", {}),
                ("both", {"secret_file": path, "return_secret": True}),
                ("return_secret False and no file", {"return_secret": False}),
                ("return_secret not a bool", {"return_secret": 1}),
                ("return_secret a string, with a file", {"secret_file": path, "return_secret": "no"}),
            ]
            for name, where in rows:
                with self.subTest(name):
                    transport = FakeTransport(created())
                    with self.assertRaises(ValueError):
                        mint_client(transport).run_keys.mint(**MINT_ARGS, **where)
                    self.assertEqual(transport.calls, [])
                    self.assertFalse(os.path.lexists(path))


class ListAndRevokeRequestTests(unittest.TestCase):
    def test_list_sends_get_and_keeps_the_services_order(self) -> None:
        transport = FakeTransport(listing(run_key_entry("rk_new"), run_key_entry("rk_old", active=False)))
        keys = mint_client(transport).run_keys.list()
        self.assertEqual([(c.method, c.url, c.body) for c in transport.calls], [("GET", RUN_KEYS_URL, None)])
        self.assertEqual([(k.id, k.active) for k in keys], [("rk_new", True), ("rk_old", False)])
        self.assertTrue(all(isinstance(k, RunKeyInfo) for k in keys))
        self.assertEqual(mint_client(FakeTransport(listing())).run_keys.list(), [])

    def test_revoke_sends_delete_with_the_id_escaped(self) -> None:
        rows = [
            (RUN_KEY_ID, f"/v1/run-keys/{RUN_KEY_ID}"),
            ("id1", "/v1/run-keys/id1"),
            ("a:b.c_d-1", "/v1/run-keys/a%3Ab.c_d-1"),
            ("x" * 128, "/v1/run-keys/" + "x" * 128),
        ]
        for run_key_id, path in rows:
            with self.subTest(run_key_id=run_key_id):
                transport = FakeTransport(revoked(run_key_id))
                self.assertEqual(mint_client(transport).run_keys.revoke(run_key_id), run_key_id)
                self.assertEqual([(c.method, c.url, c.body) for c in transport.calls], [("DELETE", RUN_KEYS_URL[: -len("/v1/run-keys")] + path, None)])

    def test_malformed_ids_are_refused_before_sending(self) -> None:
        bad: list[object] = ["a/b", "a?b", "a#b", "a%b", "a b", "a\tb", "a\nb", "a\x00b", "a\x7fb", "", "x" * 129, ".", "..", "é", None, 5]
        for run_key_id in bad:
            with self.subTest(run_key_id=repr(run_key_id)):
                transport = FakeTransport(revoked())
                with self.assertRaises(ValueError) as cm:
                    mint_client(transport).run_keys.revoke(run_key_id)  # type: ignore[arg-type]
                self.assertEqual(transport.calls, [])
                if isinstance(run_key_id, str) and len(run_key_id) > 2:  # the message does not echo the id
                    self.assertNotIn(run_key_id, str(cm.exception))

    def test_a_revocation_must_confirm_that_id(self) -> None:
        answers: list[dict[str, object]] = [
            {"id": "rk_other", "revoked": True},
            {"id": RUN_KEY_ID, "revoked": False},
            {"id": RUN_KEY_ID, "revoked": "true"},
            {"id": RUN_KEY_ID},
            {"revoked": True},
            {},
        ]
        for body in answers:
            with self.subTest(body=body):
                with self.assertRaises(UnexpectedResponse):
                    mint_client(FakeTransport(respond(200, body))).run_keys.revoke(RUN_KEY_ID)
        # a request id beside the two fields is fine
        body2: dict[str, object] = {"id": RUN_KEY_ID, "revoked": True, "request_id": "req-1"}
        self.assertEqual(mint_client(FakeTransport(respond(200, body2))).run_keys.revoke(RUN_KEY_ID), RUN_KEY_ID)


class ParseTests(unittest.TestCase):
    def test_a_201_is_parsed_into_datetimes_and_key_budgets(self) -> None:
        result = mint_client(FakeTransport(created())).run_keys.mint(**MINT_ARGS, return_secret=True)
        info = result.info
        utc = dt.UTC
        self.assertEqual(
            info,
            RunKeyInfo(
                id=RUN_KEY_ID,
                as_of=dt.datetime(2026, 3, 1, tzinfo=utc),
                budget=KeyBudget(200, 100, 2000000),
                used=KeyBudget(0, 0, 0),
                scopes=("search", "read"),
                group_id="step-412",
                label="run 7",
                parent_key_id="key_example0",
                created_at=dt.datetime(2026, 12, 10, tzinfo=utc),
                expires_at=dt.datetime(2026, 12, 21, tzinfo=utc),
                active=True,
            ),
        )
        self.assertNotIn("key", [f.name for f in dataclasses.fields(RunKeyInfo)])
        self.assertNotIn("raw", [f.name for f in dataclasses.fields(type(result))])

    def test_optional_fields_absent_or_ill_typed(self) -> None:
        wire = run_key_entry()
        for name in ("budget", "used", "scopes", "group_id", "label", "parent_key_id", "created_at"):
            del wire[name]
        info = parse_run_key(wire, status=200, request_id=None)
        self.assertEqual((info.budget, info.used, info.scopes), (KeyBudget(), KeyBudget(), ()))
        self.assertEqual((info.group_id, info.label, info.parent_key_id, info.created_at), (None, None, None, None))
        # null is absent
        nulls = run_key_entry(budget=None, used={"searches": None}, scopes=None, group_id=None, label=None, parent_key_id=None, created_at=None)
        info = parse_run_key(nulls, status=200, request_id=None)
        self.assertEqual((info.budget, info.used, info.scopes, info.group_id, info.created_at), (KeyBudget(), KeyBudget(), (), None, None))
        # present and ill-typed: refused, never coerced (the message names the field)
        ill: list[tuple[str, object]] = [
            ("budget", [200]),
            ("budget", {"searches": -1}),
            ("budget", {"reads": True}),
            ("used", {"spend_micros": 1.5}),
            ("scopes", "search"),
            ("scopes", ["search", 1]),
            ("group_id", 5),
            ("label", ["run 7"]),
            ("parent_key_id", {}),
            ("created_at", "yesterday"),
            ("created_at", "2026-12-10"),
        ]
        for name, value in ill:
            with self.subTest(field=name, value=value):
                with self.assertRaises(UnexpectedResponse) as cm:
                    parse_run_key(run_key_entry(**{name: value}), status=200, request_id=None)
                self.assertIn(f"no readable {name}", str(cm.exception))

    def test_a_missing_or_ill_typed_required_field_is_unexpected(self) -> None:
        rows: list[tuple[str, dict[str, object]]] = []
        for name in ("id", "as_of", "expires_at", "active"):
            entry = run_key_entry()
            del entry[name]
            rows.append((f"no {name}", entry))
        rows += [
            ("id of 129", run_key_entry("x" * 129)),
            ("id with a slash", run_key_entry("a/b")),
            ("id a number", run_key_entry(id=5)),
            ("as_of with a fraction", run_key_entry(as_of="2026-03-01T00:00:00.5Z")),
            ("as_of without a zone", run_key_entry(as_of="2026-03-01T00:00:00")),
            ("expires_at a date", run_key_entry(expires_at="2026-12-21")),
            ("active a string", run_key_entry(active="true")),
            ("active null", run_key_entry(active=None)),
        ]
        for name, entry in rows:
            with self.subTest(name):
                with self.assertRaises(UnexpectedResponse):
                    parse_run_key(entry, status=200, request_id=None)
                with self.assertRaises(UnexpectedResponse):
                    mint_client(FakeTransport(listing(run_key_entry("rk_ok"), entry))).run_keys.list()
        not_lists: list[dict[str, object]] = [{"run_keys": {}}, {"run_keys": None}, {}]
        for not_a_list in not_lists:
            with self.subTest(body=not_a_list):
                with self.assertRaises(UnexpectedResponse):
                    parse_listing(not_a_list, request_id=None)

    def test_a_201_missing_a_required_field_is_unexpected_and_the_key_is_revoked(self) -> None:
        # the key was minted and its secret is in hand, but the answer cannot be trusted: one DELETE, no file
        for name in ("as_of", "expires_at", "active"):
            with self.subTest(name):
                with tempfile.TemporaryDirectory() as tmp:
                    path = os.path.join(tmp, "run.key")
                    obj = json.loads(created().body)
                    del obj[name]
                    transport = FakeTransport(respond(201, obj), revoked())
                    with self.assertRaises(UnexpectedResponse) as cm:
                        mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path)
                    self.assertIn("the key was revoked", str(cm.exception))
                    self.assertEqual([c.method for c in transport.calls], ["POST", "DELETE"])
                    self.assertFalse(os.path.lexists(path))


class MintErrorTests(unittest.TestCase):
    def mint_failure(self, *responses: Any, **kwargs: Any) -> tuple[JevlinError, FakeTransport, FakeSleep, bool]:
        transport = FakeTransport(*responses)
        sleep = FakeSleep()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "run.key")
            with self.assertRaises(JevlinError) as cm:
                mint_client(transport, sleep, **kwargs).run_keys.mint(**MINT_ARGS, secret_file=path)
            left = os.path.lexists(path)
        return cm.exception, transport, sleep, left

    def test_every_code_keeps_its_class_code_and_status(self) -> None:
        classes: dict[str, type[JevlinError]] = {"AuthError": AuthError, "RequestRefused": RequestRefused}
        for status_code, code, cls_name in MINT_ERROR_ROWS:
            with self.subTest(code=code):
                exc, transport, sleep, left = self.mint_failure(error(status_code, code), error(status_code, code))
                self.assertIs(type(exc), classes[cls_name])
                self.assertEqual((exc.status, exc.code, exc.request_id), (status_code, code, "req-rk-0001"))
                self.assertEqual((len(transport.calls), sleep.calls, left), (1, [], False))
        for status_code, code in NOT_MINTED_ROWS:
            with self.subTest(code=code):
                exc, transport, sleep, left = self.mint_failure(error(status_code, code), error(status_code, code))
                self.assertIs(type(exc), ServerError)
                self.assertEqual((exc.status, exc.code), (status_code, code))
                self.assertIn("no key was minted", str(exc))
                self.assertEqual((len(transport.calls), sleep.calls, left), (1, [], False))
        for status_code, code in MAYBE_MINTED_ROWS:
            with self.subTest(code=code):
                exc, transport, sleep, left = self.mint_failure(error(status_code, code), error(status_code, code))
                self.assertIs(type(exc), ServerError)
                self.assertEqual((exc.status, exc.code), (status_code, code))
                self.assertIn("a key may have been minted: check run_keys.list()", str(exc))
                self.assertEqual((len(transport.calls), sleep.calls, left), (1, [], False))

    def test_no_http_response_is_never_retried(self) -> None:
        exc, transport, sleep, left = self.mint_failure(no_response("timeout"), created())
        self.assertIs(type(exc), TransportError)
        assert isinstance(exc, TransportError)
        self.assertEqual(exc.reason, "timeout")
        self.assertIn("a key may have been minted: check run_keys.list()", str(exc))
        self.assertEqual((len(transport.calls), sleep.calls, left), (1, [], False))

    def test_rate_limited_is_retried_per_the_policy(self) -> None:
        transport = FakeTransport(error(429, "rate_limited", headers={"Retry-After": "2"}), created())
        sleep = FakeSleep()
        result = mint_client(transport, sleep).run_keys.mint(**MINT_ARGS, return_secret=True)
        self.assertEqual(result.info.id, RUN_KEY_ID)
        self.assertEqual((len(transport.calls), sleep.calls), (2, [2.0]))
        self.assertEqual(transport.calls[0].body, transport.calls[1].body)

    def test_a_retry_after_past_the_ceiling_is_one_request(self) -> None:
        exc, transport, sleep, left = self.mint_failure(error(429, "rate_limited", headers={"Retry-After": "301"}), created())
        self.assertIs(type(exc), RetryAfterTooLong)
        self.assertEqual((exc.status, exc.code), (429, "rate_limited"))
        self.assertEqual((len(transport.calls), sleep.calls, left), (1, [], False))

    def test_run_key_not_revoked_keeps_a_redacted_message(self) -> None:
        message = (
            f"run key {RUN_KEY_ID} was stored but could not be loaded or revoked; minted by {LEAK_1} with {MINTING}"
            "\x07 and sr-" "SENTINELLEAK\x00-1 ‮"
        )
        exc, transport, sleep, left = self.mint_failure(error(500, "run_key_not_revoked", message), created())
        self.assertIs(type(exc), RunKeyNotRevoked)
        assert isinstance(exc, RunKeyNotRevoked)
        self.assertIsInstance(exc, ServerError)
        self.assertEqual((exc.status, exc.code), (500, "run_key_not_revoked"))
        self.assertEqual(
            exc.message,
            # another sr- key is redacted; the client's own key is removed (before the redaction, so none of it stays)
            f"run key {RUN_KEY_ID} was stored but could not be loaded or revoked; minted by sr-<redacted> with "
            " and sr-<redacted> ",
        )
        self.assertEqual((len(transport.calls), sleep.calls, left), (1, [], False))
        for text in (str(exc), repr(exc), repr(exc.args)):
            self.assertNotIn(RUN_KEY_ID, text)  # no server text in str or repr
            self.assertNotIn("stored but", text)
            self.assertEqual(leaked(text), [])
        self.assertEqual(leaked(exc.message or ""), [])

    def test_the_kept_message_drops_the_clients_key_and_is_cut(self) -> None:
        # a key the sr- pattern does not catch (an underscore form) is still removed
        odd_key = "sr_SENTINELMINTING_77b2e1aa90"

        def failure(message: str) -> RunKeyNotRevoked:
            client = Client(BASE_URL, Secret(odd_key), transport=FakeTransport(error(500, "run_key_not_revoked", message)), sleep=FakeSleep())
            with self.assertRaises(RunKeyNotRevoked) as cm:
                client.run_keys.mint(**MINT_ARGS, return_secret=True)
            return cm.exception

        exc = failure(f"id {RUN_KEY_ID}; key {odd_key}; split {odd_key[:10]}\x01{odd_key[10:]}; joined sr_SENTINEL{odd_key}MINTING_77b2e1aa90")
        self.assertEqual(exc.message, f"id {RUN_KEY_ID}; key ; split ; joined ")
        self.assertEqual(len(failure("x" * 1000).message or ""), 300)
        # a key with a character outside the sr- token's class is removed whole, before the redaction could split it
        dotted = "sr-" + "SENTINELMINTING.77b2e1aa90"
        client = Client(BASE_URL, Secret(dotted), transport=FakeTransport(error(500, "run_key_not_revoked", f"id {RUN_KEY_ID} by {dotted}")), sleep=FakeSleep())
        with self.assertRaises(RunKeyNotRevoked) as cm:
            client.run_keys.mint(**MINT_ARGS, return_secret=True)
        self.assertEqual(cm.exception.message, f"id {RUN_KEY_ID} by ")
        self.assertEqual(failure("").message, "")
        # a message that is not a string is no message
        transport = FakeTransport(respond(500, {"code": "run_key_not_revoked", "message": ["x"]}))
        with self.assertRaises(RunKeyNotRevoked) as cm2:
            mint_client(transport).run_keys.mint(**MINT_ARGS, return_secret=True)
        self.assertIsNone(cm2.exception.message)

    def test_any_case_and_any_dash_is_redacted(self) -> None:
        # the redaction is case-insensitive and knows the Unicode dashes
        def kept(message: str) -> str | None:
            with self.assertRaises(RunKeyNotRevoked) as cm:
                mint_client(FakeTransport(error(500, "run_key_not_revoked", message))).run_keys.mint(**MINT_ARGS, return_secret=True)
            return cm.exception.message

        for prefix in ("SR-", "Sr-", "sR-"):
            with self.subTest(prefix=prefix):
                self.assertEqual(kept(f"id 7 minted by {prefix}SENTINELLEAK-1"), "id 7 minted by sr-<redacted>")
        for dash in ("\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2015", "\u2212", "\ufe58", "\ufe63", "\uff0d"):
            with self.subTest(dash=ascii(dash)):
                self.assertEqual(kept(f"by sr{dash}SENTINELLEAK-1."), "by sr-<redacted>")
                self.assertEqual(kept("by sr-" + f"SENTINEL{dash}LEAK-1."), "by sr-<redacted>")  # a dash inside the tail
                self.assertEqual(kept(f"by SR{dash}SENTINELLEAK{dash}1."), "by sr-<redacted>")
        # the token runs over every character a minted key may hold (printable ASCII but space)
        self.assertEqual(kept(f"key sr-!{LEAK_1[3:]} and SR-{LEAK_1[3:]}!~x, then id 7"), "key sr-<redacted> and sr-<redacted> then id 7")
        self.assertEqual(kept('by "sr-a<b>c{d}" ok'), 'by "sr-<redacted> ok')
        # a bare prefix, with any dash, is a token too
        for bare in ("key sr-", "key SR-", "key sr\u2010", "key sr\uff0d ok"):
            with self.subTest(bare=ascii(bare)):
                self.assertEqual(kept(bare), "key sr-<redacted>" + (" ok" if bare.endswith(" ok") else ""))
        # the client's own key, in another case, is removed
        self.assertEqual(kept(f"by {MINTING.upper()} and {MINTING.title()}."), "by  and .")
        # a token joined only once the Unicode dashes are dropped is still redacted
        self.assertEqual(kept("by s\u2010r-SENTINELLEAK-1."), "by sr-<redacted>")
        for message in (f"by {LEAK_1.upper()}", f"by sr\u2010{LEAK_1[3:]}", f"by {MINTING.swapcase()}"):
            with self.subTest(message=ascii(message)):
                self.assertEqual(leaked(kept(message) or ""), [])

    def test_only_printable_ascii_is_kept_so_nothing_splits_a_key(self) -> None:
        def kept(message: str) -> str | None:
            with self.assertRaises(RunKeyNotRevoked) as cm:
                mint_client(FakeTransport(error(500, "run_key_not_revoked", message))).run_keys.mint(**MINT_ARGS, return_secret=True)
            return cm.exception.message

        # a key split by a non-ASCII space, a zero-width character or a look-alike letter (Kelvin sign) is joined
        # back and redacted whole: no tail of it stays
        for split in ("\u00a0", "\u200b", "\u2028", "\u3000"):
            with self.subTest(split=ascii(split)):
                self.assertEqual(kept(f"by {LEAK_1[:12]}{split}{LEAK_1[12:]}."), "by sr-<redacted>")
                self.assertEqual(kept(f"by {MINTING[:12]}{split}{MINTING[12:]}."), "by .")
        self.assertEqual(kept("by sr-" "SENTINEL\u212aEY-9f8e7d6c5b."), "by sr-<redacted>")
        self.assertEqual(kept("caf\u00e9 \u2014 id 7"), "caf  id 7")

    def test_a_long_message_is_not_kept_and_the_work_stays_bounded(self) -> None:
        def kept(message: str) -> str | None:
            transport = FakeTransport(error(500, "run_key_not_revoked", message))
            with self.assertRaises(RunKeyNotRevoked) as cm:
                mint_client(transport).run_keys.mint(**MINT_ARGS, return_secret=True)
            return cm.exception.message

        self.assertEqual(kept("y" * 8192), "y" * 300)
        self.assertIsNone(kept("y" * 8193))
        # a message built so each removal of the client's key joins a new one: still bounded, still no key
        nested = MINTING
        while (len(nested) + len(MINTING)) * 31 // 29 + 1 <= 8192:
            nested = MINTING[:10] + nested + MINTING[10:]
        message = nested.replace("sr-", "\x00sr-")  # control characters inside: dropped first
        self.assertLessEqual(len(message), 8192)
        self.assertGreater(len(message), 7500)
        started = time.monotonic()
        result = kept(message)
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertEqual(result, "")  # every nested copy of the key removed

    def test_only_the_mint_keeps_a_message(self) -> None:
        # a 500 run_key_not_revoked on a listing is an ordinary ServerError with no message (list retries once)
        transport = FakeTransport(error(500, "run_key_not_revoked", f"id {RUN_KEY_ID}"), error(500, "run_key_not_revoked", "x"))
        with self.assertRaises(ServerError) as cm:
            mint_client(transport).run_keys.list()
        self.assertIs(type(cm.exception), ServerError)
        self.assertIsNone(cm.exception.message)


class ListAndRevokeErrorTests(unittest.TestCase):
    def test_their_codes(self) -> None:
        calls: list[tuple[str, Callable[[Any], object], int, str, type[JevlinError]]] = [
            ("revoke unknown", lambda c: c.run_keys.revoke(RUN_KEY_ID), 404, "run_key_not_found", RequestRefused),
            ("revoke by a run key", lambda c: c.run_keys.revoke(RUN_KEY_ID), 403, "pinned_key_dated_only", AuthError),
            ("list without scope", lambda c: c.run_keys.list(), 403, "scope", AuthError),
            ("list on live", lambda c: c.run_keys.list(), 404, "unknown_route", RequestRefused),
            ("list with a revoked key", lambda c: c.run_keys.list(), 401, "bad_key", AuthError),
        ]
        for name, call, status_code, code, cls in calls:
            with self.subTest(name):
                transport = FakeTransport(error(status_code, code), error(status_code, code))
                with self.assertRaises(cls) as cm:
                    call(mint_client(transport))
                self.assertEqual((cm.exception.status, cm.exception.code), (status_code, code))
                self.assertEqual(len(transport.calls), 1)

    def test_list_and_revoke_retry_a_503_once_like_any_call(self) -> None:
        for name, answer in (("list", listing(run_key_entry())), ("revoke", revoked())):
            with self.subTest(name):
                transport = FakeTransport(error(503, "paused"), answer)
                sleep = FakeSleep()
                client = mint_client(transport, sleep)
                if name == "list":
                    self.assertEqual(len(client.run_keys.list()), 1)
                else:
                    self.assertEqual(client.run_keys.revoke(RUN_KEY_ID), RUN_KEY_ID)
                self.assertEqual((len(transport.calls), sleep.calls), (2, [2.0]))


if __name__ == "__main__":
    unittest.main()
