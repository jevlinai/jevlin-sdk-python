"""Where the minted secret goes, its file, and the 201s that cannot be delivered. Security tests."""
import contextlib
import dataclasses
import errno
import io
import json
import os
import pickle
import stat
import sys
import tempfile
import traceback
import unittest
from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock

import jevlin.run_keys
from jevlin import (
    Client,
    ConfigError,
    HttpResponse,
    JevlinError,
    KeySource,
    MintResult,
    RetryPolicy,
    RunKeyInfo,
    RunKeyMismatch,
    RunKeyNotRevoked,
    RunKeyWriteError,
    UnexpectedResponse,
)
from tests.fakes import BASE_URL, CUTOFF, Call, FakeSleep, FakeTransport, LogCapture, Scripted, no_response, ok, search_body
from tests.run_key_fixtures import (
    LEAK_1,
    LEAK_2,
    MINT_ARGS,
    MINTED,
    MINTING,
    RUN_KEY_ID,
    RUN_KEYS_URL,
    created,
    created_body,
    error,
    leaked,
    listing,
    mint_client,
    respond,
    revoked,
    run_key_entry,
)

POSIX = hasattr(os, "O_NOFOLLOW")
Answers = Callable[[], tuple[HttpResponse, ...]]


def rendered_with_locals(exc: BaseException) -> str:
    """The traceback with every frame's locals, the context and cause chain included."""
    return "".join(traceback.TracebackException(type(exc), exc, exc.__traceback__, capture_locals=True).format())


def raised(call: Callable[[], object]) -> BaseException:
    """The exception `call` raises, with its traceback (assertRaises drops it)."""
    try:
        call()
    except BaseException as e:  # noqa: BLE001
        return e
    raise AssertionError("expected an exception")


def texts_of(exc: BaseException) -> list[str]:
    message = getattr(exc, "message", None)
    return [str(exc), repr(exc), repr(exc.args), "".join(traceback.format_exception(exc)), str(message)]


@contextlib.contextmanager
def outputs() -> Iterator[list[str]]:
    """Captures stdout, stderr and every log record at DEBUG; yields a list that holds their text on exit."""
    out, err = io.StringIO(), io.StringIO()
    captured: list[str] = []
    with LogCapture().active() as logs, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            yield captured
        finally:
            captured.extend([out.getvalue(), err.getvalue(), logs.text()])


@contextlib.contextmanager
def tmp_path(name: str = "run.key") -> Iterator[str]:
    with tempfile.TemporaryDirectory() as tmp:
        yield os.path.join(tmp, name)


def failing_write(*args: Any, **kwargs: Any) -> int:
    raise OSError(errno.ENOSPC, "No space left on device")


class SecretFileTests(unittest.TestCase):
    def assert_clean(self, texts: list[str]) -> None:
        for text in texts:
            self.assertEqual(leaked(text), [], text[:200])

    def test_secret_file_is_0600_and_created_first(self) -> None:
        with tmp_path() as path:
            seen: list[tuple[bool, int, int]] = []

            def answer(call: Call) -> HttpResponse:
                st = os.lstat(path)  # the file exists before the request is sent
                seen.append((stat.S_ISREG(st.st_mode), st.st_size, stat.S_IMODE(st.st_mode)))
                return created()

            transport = FakeTransport(answer)
            result = mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path)
            self.assertEqual(seen, [(True, 0, 0o600)] if POSIX else [(True, 0, seen[0][2])])
            if POSIX:
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            with open(path, "rb") as f:
                self.assertEqual(f.read(), (MINTED + "\n").encode())
            self.assertIsNone(result.secret)
            self.assertEqual(result.info.id, RUN_KEY_ID)
            self.assertEqual(KeySource.from_file(path).reveal(), MINTED)  # the key reader takes the file as written

    def test_the_secret_is_in_no_output(self) -> None:
        # the error paths: none of their exception text, stdout, stderr or log records holds the minted key
        bad_502 = respond(502, {"code": "reload_failed", "key": MINTED, "message": MINTED})
        paths: list[tuple[str, tuple[Any, ...], type[JevlinError], bool]] = [
            ("400", (error(400, "invalid_request", MINTED),), JevlinError, False),
            ("409", (error(409, "run_keys_limit", MINTED),), JevlinError, False),
            ("429", (error(429, "rate_limited", MINTED, {"Retry-After": "301"}),), JevlinError, False),
            ("502 with a key in its body", (bad_502,), JevlinError, False),
            ("500 run_key_not_revoked", (error(500, "run_key_not_revoked", f"id {RUN_KEY_ID} key {MINTED}"),), RunKeyNotRevoked, False),
            ("write failure", (created(), revoked()), RunKeyWriteError, True),
        ]
        for name, responses, cls, write_fails in paths:
            with self.subTest(name):
                with tmp_path() as path, outputs() as captured:
                    transport = FakeTransport(*responses)
                    patch: contextlib.AbstractContextManager[Any] = (
                        mock.patch("os.write", failing_write) if write_fails else contextlib.nullcontext()
                    )
                    with patch, self.assertRaises(cls) as cm:
                        mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path)
                    self.assertFalse(os.path.lexists(path))
                self.assert_clean(captured + texts_of(cm.exception))
        # the success paths: the result and its info hold no part of the key
        with tmp_path() as path, outputs() as captured:
            result = mint_client(FakeTransport(created())).run_keys.mint(**MINT_ARGS, secret_file=path)
        self.assert_clean(captured + [repr(result), str(result), repr(result.info), repr(dataclasses.asdict(result.info))])
        with outputs() as captured:
            result = mint_client(FakeTransport(created())).run_keys.mint(**MINT_ARGS, return_secret=True)
        secret = result.secret
        assert secret is not None
        self.assert_clean(captured + [repr(result), str(result), repr(result.info), repr(dataclasses.asdict(result.info))])
        self.assert_clean([repr(secret), str(secret), f"{secret}", format(secret, "")])
        self.assertIn("Secret(<redacted>)", repr(result))
        with self.assertRaises(TypeError):
            pickle.dumps(secret)
        with self.assertRaises(TypeError):
            pickle.dumps(result)
        self.assertEqual(secret.reveal(), MINTED)  # handed back, to the caller only

    def test_no_frame_of_a_mint_error_holds_a_key(self) -> None:
        # answers that do not echo a key: no frame, context or cause of the error holds the minting or minted key
        # each answer is built inside the call (a factory), so no frame of the test itself holds a 201's key
        paths: list[tuple[str, Answers, type[BaseException], bool]] = [
            ("400", lambda: (error(400, "invalid_request"),), JevlinError, False),
            ("no response", lambda: (no_response(),), JevlinError, False),
            ("500", lambda: (error(500, "internal"),), JevlinError, False),
            ("not revoked", lambda: (error(500, "run_key_not_revoked", f"id {RUN_KEY_ID}"),), RunKeyNotRevoked, False),
            ("write failure", lambda: (created(), revoked()), RunKeyWriteError, True),
            ("bad key", lambda: (created(key="not-a-run-key"), revoked()), RunKeyWriteError, False),
            ("no id", lambda: (respond(201, {k: v for k, v in created_body().items() if k != "id"}),), UnexpectedResponse, False),
            ("bad as_of", lambda: (created(as_of="2026-03-01"), revoked()), UnexpectedResponse, False),
            # another 2xx that carries a whole key; a 5xx whose body was too large
            ("200 with a key", lambda: (respond(200, created_body()),), UnexpectedResponse, False),
            ("202 with a key", lambda: (respond(202, created_body()),), UnexpectedResponse, False),
            ("502 too large", lambda: (HttpResponse(status=502, error="body too large"),), UnexpectedResponse, False),
        ]
        for name, make, cls, write_fails in paths:
            with self.subTest(name):
                with tmp_path() as path:
                    patch: contextlib.AbstractContextManager[Any] = (
                        mock.patch("os.write", failing_write) if write_fails else contextlib.nullcontext()
                    )
                    with patch:
                        exc = raised(lambda: mint_client(FakeTransport(*make())).run_keys.mint(**MINT_ARGS, secret_file=path))
                self.assertIsInstance(exc, cls)
                text = rendered_with_locals(exc)
                self.assertIn("self = RunKeys(Client(base_url=", text)  # the locals really were rendered
                self.assertEqual(leaked(text), [])
                if name in ("no response", "500", "not revoked", "200 with a key", "202 with a key", "502 too large"):
                    self.assertIsNone(exc.__context__)  # the replaced error, and its frames, are gone

    def test_a_replaced_mint_error_drops_the_raw_answer(self) -> None:
        # a 502 whose body wrongly holds a key: the error that replaces it carries no context, so no frame of the
        # raw answer survives, even rendered with every local
        exc = raised(
            lambda: mint_client(FakeTransport(respond(502, {"code": "reload_failed", "key": MINTED}))).run_keys.mint(
                **MINT_ARGS, return_secret=True
            )
        )
        self.assertIsInstance(exc, JevlinError)
        self.assertIsNone(exc.__context__)
        self.assertIsNone(exc.__cause__)
        self.assertEqual(leaked(rendered_with_locals(exc)), [])

    @unittest.skipUnless(POSIX, "a directory is fsynced on POSIX only")
    def test_the_directory_is_fsynced_before_sending(self) -> None:
        real_fsync = os.fsync
        order: list[str] = []

        def recording_fsync(fd: int) -> None:
            order.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
            real_fsync(fd)

        def answer(call: Call) -> HttpResponse:
            order.append("send")
            return created()

        with tmp_path() as path, mock.patch("os.fsync", recording_fsync):
            mint_client(FakeTransport(answer)).run_keys.mint(**MINT_ARGS, secret_file=path)
        self.assertEqual(order, ["dir", "send", "file"])

    @unittest.skipUnless(POSIX, "a directory is fsynced on POSIX only")
    def test_a_directory_that_cannot_be_synced_sends_nothing(self) -> None:
        real_fsync = os.fsync

        def dir_fails(fd: int) -> None:
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EIO, "Input/output error")
            real_fsync(fd)

        transport = FakeTransport(created())
        with tmp_path() as path, mock.patch("os.fsync", dir_fails):
            with self.assertRaises(ConfigError) as cm:
                mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path)
            self.assertFalse(os.path.lexists(path))
        self.assertEqual(transport.calls, [])
        self.assertNotIn(path, str(cm.exception))

    def test_refuses_an_existing_or_linked_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            existing = os.path.join(tmp, "existing.key")
            with open(existing, "w") as f:
                f.write("x\n")
            target_missing = os.path.join(tmp, "never-created")
            link_to_missing = os.path.join(tmp, "dangling.key")
            link_to_existing = os.path.join(tmp, "link.key")
            rows: list[tuple[str, str]] = [
                ("an existing file", existing),
                ("a missing directory", os.path.join(tmp, "no-such-dir", "run.key")),
                ("a directory", os.path.join(tmp, "a-directory")),  # inside tmp: its parent is the private tmp
            ]
            os.mkdir(os.path.join(tmp, "a-directory"))
            if POSIX:
                os.symlink(target_missing, link_to_missing)
                os.symlink(existing, link_to_existing)
                rows += [("a link to nothing", link_to_missing), ("a link to a file", link_to_existing)]
            for name, path in rows:
                with self.subTest(name):
                    transport = FakeTransport(created())
                    with self.assertRaises(ConfigError) as cm:
                        mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path)
                    self.assertEqual(transport.calls, [])
                    self.assertNotIn(tmp, str(cm.exception))
                    self.assertIsNone(cm.exception.__context__)  # no OSError, which would name the path
            with open(existing) as f:
                self.assertEqual(f.read(), "x\n")
            self.assertFalse(os.path.lexists(target_missing))
            self.assertFalse(os.path.lexists(os.path.join(tmp, "no-such-dir")))
            for bad in (5, b"/tmp/run.key", ""):
                with self.subTest(path=repr(bad)):
                    transport = FakeTransport(created())
                    with self.assertRaises(ConfigError):
                        mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=bad)  # type: ignore[arg-type]
                    self.assertEqual(transport.calls, [])

    def test_a_failed_mint_leaves_no_file(self) -> None:
        rows: list[tuple[str, tuple[Any, ...], RetryPolicy | None]] = [
            ("400", (error(400, "invalid_request"),), None),
            ("409", (error(409, "run_keys_limit"),), None),
            (
                "429 until the wait is spent",
                (error(429, "rate_limited", headers={"Retry-After": "5"}), error(429, "rate_limited", headers={"Retry-After": "5"})),
                RetryPolicy(max_total_wait_s=5),
            ),
            ("502", (error(502, "reload_failed"), error(502, "reload_failed")), None),
            ("500 not revoked", (error(500, "run_key_not_revoked"),), None),
            ("no response", (no_response(),), None),
            ("200 instead of 201", (respond(200, created_body()),), None),
            ("201 not JSON", (HttpResponse(status=201, body=b"not json"),), None),
        ]
        for name, responses, retry in rows:
            with self.subTest(name):
                with tmp_path() as path:
                    with self.assertRaises(JevlinError):
                        mint_client(FakeTransport(*responses), retry=retry).run_keys.mint(**MINT_ARGS, secret_file=path)
                    self.assertFalse(os.path.lexists(path))
                    self.assertEqual(os.listdir(os.path.dirname(path)), [])

    def test_a_failed_write_revokes_the_key(self) -> None:
        for delete_answer, expect_revoked in ((revoked(), True), (error(500, "internal"), False), (no_response(), False)):
            with self.subTest(revoked=expect_revoked, answer=delete_answer.status):
                with tmp_path() as path, outputs() as captured:
                    transport = FakeTransport(created(), delete_answer, revoked())
                    with mock.patch("os.write", failing_write), self.assertRaises(RunKeyWriteError) as cm:
                        mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path)
                    self.assertFalse(os.path.lexists(path))
                exc = cm.exception
                self.assertEqual((exc.run_key_id, exc.revoked), (RUN_KEY_ID, expect_revoked))
                self.assertIn(f"run_key_id={RUN_KEY_ID}", str(exc))
                calls = [(c.method, c.url) for c in transport.calls]
                self.assertEqual(calls, [("POST", RUN_KEYS_URL), ("DELETE", f"{RUN_KEYS_URL}/{RUN_KEY_ID}")])  # one DELETE
                self.assertEqual(leaked("\n".join(captured + texts_of(exc))), [])

    def test_the_minted_key_travels_only_in_the_authorization_header(self) -> None:
        with tmp_path() as path:
            mint_client(FakeTransport(created())).run_keys.mint(**MINT_ARGS, secret_file=path)
            with outputs() as captured:
                transport = FakeTransport(ok(search_body(source="key")))
                client = Client(BASE_URL, KeySource.from_file(path), transport=transport, sleep=FakeSleep(), pinned_as_of=CUTOFF)
                client.search("example query")
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call.headers["Authorization"], "Bearer " + MINTED)
        others = [v for k, v in call.headers.items() if k != "Authorization"]
        self.assertEqual(leaked("\n".join([call.url, (call.body or b"").decode(), *others, repr(client)])), [])
        self.assertEqual(call.json(), {"query": "example query"})
        self.assertEqual(leaked("\n".join(captured)), [])

    def test_list_and_revoke_never_show_a_secret(self) -> None:
        with outputs() as captured:
            keys = mint_client(FakeTransport(listing(run_key_entry("rk_new", key=LEAK_2), run_key_entry()))).run_keys.list()
            gone = mint_client(FakeTransport(respond(200, {"id": RUN_KEY_ID, "revoked": True, "key": LEAK_2}))).run_keys.revoke(RUN_KEY_ID)
        self.assertEqual([k.id for k in keys], ["rk_new", RUN_KEY_ID])
        self.assertEqual(gone, RUN_KEY_ID)
        texts = captured + [repr(keys), str(keys), repr([dataclasses.asdict(k) for k in keys])]
        self.assertEqual(leaked("\n".join(texts)), [])
        # a listing that fails on its second entry: no frame holds the first entry's key
        bad = run_key_entry("rk_bad")
        del bad["as_of"]
        exc = raised(lambda: mint_client(FakeTransport(listing(run_key_entry("rk_new", key=LEAK_2), bad))).run_keys.list())
        self.assertIsInstance(exc, UnexpectedResponse)
        text = rendered_with_locals(exc)
        self.assertIn("entries = [", text)  # the listing's locals really were rendered
        self.assertEqual(leaked(text), [])

    def test_a_listing_scrubs_each_listed_key_and_the_clients_key(self) -> None:
        # an entry's label echoes its own key field
        entries = [
            run_key_entry("rk_new", key=LEAK_2, label=LEAK_2, parent_key_id=f"p-{LEAK_2.upper()}", notes={"deep": [LEAK_2]}),
            run_key_entry("rk_old", label=f"run by {MINTING.swapcase()}"),
            run_key_entry(label=f"also {LEAK_2}"),  # another entry's key is scrubbed here too
        ]
        with outputs() as captured:
            keys = mint_client(FakeTransport(listing(*entries))).run_keys.list()
        self.assertEqual([k.id for k in keys], ["rk_new", "rk_old", RUN_KEY_ID])
        self.assertEqual([k.label for k in keys], ["<redacted>", "run by <redacted>", "also <redacted>"])
        self.assertEqual(keys[0].parent_key_id, "p-<redacted>")
        texts = captured + [repr(keys), str(keys), repr([dataclasses.asdict(k) for k in keys])]
        self.assertEqual(leaked("\n".join(texts)), [])
        # an id that held a key is no readable id: the listing fails closed, with no key in any frame
        exc = raised(lambda: mint_client(FakeTransport(listing(run_key_entry(MINTING)))).run_keys.list())
        self.assertIsInstance(exc, UnexpectedResponse)
        self.assertEqual(leaked(rendered_with_locals(exc)), [])


class ListingMetadataTests(unittest.TestCase):
    """A listing's request id and the replacement itself: neither may carry a listed credential."""

    def test_a_request_id_that_echoes_a_listed_key_is_dropped(self) -> None:
        # the same credential in an entry's key and id and in the request id: the id fails closed, and the error
        # built for it carries no credential
        rows: list[tuple[str, str, HttpResponse]] = []
        for name, echo in (("a listed key", LEAK_2), ("the client's key in another case", MINTING.swapcase())):
            entry = run_key_entry(echo, key=LEAK_2)
            rows.append((f"{name}, in X-Request-Id", echo, respond(200, {"run_keys": [entry]}, {"X-Request-Id": echo})))
            rows.append((f"{name}, in the body's request_id", echo, respond(200, {"run_keys": [entry], "request_id": echo})))
        for name, echo, answer in rows:
            with self.subTest(name):
                client = mint_client(FakeTransport(answer))  # built here: no frame of the error holds the answer
                with outputs() as captured:
                    exc = raised(lambda: client.run_keys.list())
                self.assertIsInstance(exc, UnexpectedResponse)
                assert isinstance(exc, UnexpectedResponse)
                self.assertIsNone(exc.request_id)
                text = rendered_with_locals(exc) + "".join(captured) + "".join(texts_of(exc))
                self.assertEqual(leaked(text), [])
                self.assertNotIn(echo.lower(), text.lower())

    def test_a_replacement_never_builds_a_listed_key(self) -> None:
        # with one listed key replaced, `sr-sr-…` reads `sr-<redacted>`, itself a listed key here: it is replaced too
        other, spelled = LEAK_1, "sr-<redacted>"
        for keys in ((other, spelled), (spelled, other)):
            with self.subTest(order=keys):
                entries = [
                    run_key_entry("rk_a", key=keys[0], label=f"sr-{other}"),
                    run_key_entry("rk_b", key=keys[1], label=f"SR-{other.upper()} and sr-{other}"),
                ]
                listed = mint_client(FakeTransport(listing(*entries))).run_keys.list()
                labels = [k.label or "" for k in listed]
                self.assertEqual(labels, ["<redacted>", "<redacted> and <redacted>"])
                for label in labels:
                    self.assertNotIn(spelled, label.lower())
                    self.assertNotIn(other.lower(), label.lower())

    def test_a_key_the_token_spells_empties_the_string(self) -> None:
        # replacing a needle that `<redacted>` holds would never end: the string becomes empty, at once
        with mock.patch("jevlin.run_keys._replace_all", wraps=jevlin.run_keys._replace_all) as replace:
            self.assertEqual(jevlin.run_keys.scrub_keys(["a redaction", "kept"], ["DACT"]), ["", "kept"])
        replace.assert_not_called()
        # and a string still changing after the last pass is emptied, not returned half scrubbed
        with mock.patch("jevlin.run_keys._SCRUB_PASSES", 1):
            self.assertEqual(jevlin.run_keys.scrub_keys(f"sr-{LEAK_1}", ["sr-<redacted>", LEAK_1]), "")
        self.assertEqual(jevlin.run_keys.scrub_keys(f"sr-{LEAK_1}", ["sr-<redacted>", LEAK_1]), "<redacted>")


class UnexpectedMintStatusTests(unittest.TestCase):
    """An answer to a mint that may still have minted a key says so."""

    def test_another_2xx_or_an_unread_5xx_may_have_minted(self) -> None:
        rows: list[tuple[str, Callable[[], HttpResponse]]] = [
            ("200", lambda: respond(200, created_body())),
            ("202", lambda: respond(202, created_body())),
            ("204", lambda: respond(204)),
            ("200 not JSON", lambda: HttpResponse(status=200, body=b"<html>")),
            ("500 too large", lambda: HttpResponse(status=500, error="body too large")),
            ("502 too large", lambda: HttpResponse(status=502, error="body too large")),
            ("503 not read", lambda: HttpResponse(status=503, error="body not read")),
        ]
        for name, make in rows:
            with self.subTest(name):
                with tmp_path() as path:
                    transport = FakeTransport(make())
                    exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
                    self.assertFalse(os.path.lexists(path))
                self.assertIs(type(exc), UnexpectedResponse)
                self.assertIn("a key may have been minted: check run_keys.list()", str(exc))
                self.assertEqual([c.method for c in transport.calls], ["POST"])
                self.assertIsNone(exc.__context__)
                self.assertEqual(leaked(rendered_with_locals(exc)), [])

    def test_a_4xx_too_large_is_unchanged(self) -> None:
        transport = FakeTransport(HttpResponse(status=400, error="body too large"))
        with self.assertRaises(UnexpectedResponse) as cm:
            mint_client(transport).run_keys.mint(**MINT_ARGS, return_secret=True)
        self.assertIn("response body too large", str(cm.exception))
        self.assertNotIn("minted", str(cm.exception))


@unittest.skipUnless(POSIX, "an open file is renamed, unlinked and replaced on POSIX only")
class ReplacedPathTests(unittest.TestCase):
    """The secret file's path must still name the file the mint created, before the write and after the
    fsync; and the custody checks (the created file's mode, the identity check before a removal)."""

    def mint_with(self, path: str, during: Callable[[], None]) -> tuple[BaseException, list[str]]:
        """Mints with `during` run while the request is out; the path no longer names the file before the write,
        so nothing at all may be written (the check before the write, not only the one after the fsync)."""
        real_write = os.write
        writes: list[int] = []

        def counting_write(fd: int, data: Any) -> int:
            writes.append(fd)
            return real_write(fd, data)

        def answer(call: Call) -> HttpResponse:
            during()
            return created()

        transport = FakeTransport(answer, revoked())
        with mock.patch("os.write", counting_write):
            exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
        self.assertEqual(writes, [])
        return exc, [c.method for c in transport.calls]

    def assert_revoked(self, exc: BaseException, methods: list[str]) -> None:
        self.assertIsInstance(exc, RunKeyWriteError)
        assert isinstance(exc, RunKeyWriteError)
        self.assertEqual((exc.run_key_id, exc.revoked, methods), (RUN_KEY_ID, True, ["POST", "DELETE"]))
        self.assertEqual(leaked(rendered_with_locals(exc)), [])

    def test_a_path_unlinked_while_in_flight(self) -> None:
        # the empty file is removed while the request is out
        with tmp_path() as path:
            exc, methods = self.mint_with(path, lambda: os.unlink(path))
            self.assert_revoked(exc, methods)
            self.assertFalse(os.path.lexists(path))

    def test_a_path_replaced_while_in_flight(self) -> None:
        # replaced by another 0600 file: the other file is not written to and not removed
        with tmp_path() as path:
            def replace() -> None:
                os.unlink(path)
                with open(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
                    f.write("other\n")

            exc, methods = self.mint_with(path, replace)
            self.assert_revoked(exc, methods)
            with open(path) as f:
                self.assertEqual(f.read(), "other\n")

    def test_a_path_replaced_by_a_link_to_the_file(self) -> None:
        with tmp_path() as path:
            moved = path + ".moved"

            def relink() -> None:
                os.rename(path, moved)
                os.symlink(moved, path)

            exc, methods = self.mint_with(path, relink)
            self.assert_revoked(exc, methods)
            self.assertTrue(os.path.islink(path))
            self.assertEqual(os.path.getsize(moved), 0)  # nothing was written

    def test_a_path_moved_between_the_write_and_the_fsync(self) -> None:
        # the check after the fsync: the key went to a file the path no longer names, so it is wiped and revoked
        real_fsync = os.fsync
        with tmp_path() as path:
            moved = path + ".moved"

            def move_then_sync(fd: int) -> None:
                if not stat.S_ISDIR(os.fstat(fd).st_mode) and os.path.lexists(path):
                    os.rename(path, moved)
                real_fsync(fd)

            transport = FakeTransport(created(), revoked())
            with mock.patch("os.fsync", move_then_sync):
                exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
            self.assert_revoked(exc, [c.method for c in transport.calls])
            self.assertFalse(os.path.lexists(path))
            with open(moved, "rb") as f:
                self.assertEqual(f.read(), b"")  # the key written there was wiped

    def test_a_created_file_with_group_or_other_bits_is_refused(self) -> None:
        # the mode check of the created file (a filesystem that ignores the mode): ConfigError, nothing sent, removed
        real_fstat = os.fstat
        for mode in (stat.S_IFREG | 0o644, stat.S_IFREG | 0o604, stat.S_IFDIR | 0o700):
            with self.subTest(mode=oct(mode)):

                def loose(fd: int) -> os.stat_result:
                    st = real_fstat(fd)
                    return os.stat_result((mode, *tuple(st)[1:10]))

                transport = FakeTransport(created())
                with tmp_path() as path:
                    with mock.patch("os.fstat", loose):
                        with self.assertRaises(ConfigError):
                            mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path)
                    self.assertFalse(os.path.lexists(path))
                self.assertEqual(transport.calls, [])

    def test_a_directory_others_can_change_is_refused_before_sending(self) -> None:
        if sys.platform == "win32":
            self.skipTest("POSIX file ownership")
        # the secret file's directory must be the trainer's alone
        for mode in (0o777, 0o770, 0o730, 0o703, 0o1777):
            with self.subTest(mode=oct(mode)):
                with tmp_path() as path:
                    os.chmod(os.path.dirname(path), mode)
                    transport = FakeTransport(created())
                    with self.assertRaises(ValueError) as cm:
                        mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path)
                    self.assertFalse(os.path.lexists(path))
                    os.chmod(os.path.dirname(path), 0o700)
                self.assertEqual(transport.calls, [])
                self.assertNotIn(path, str(cm.exception))
        # owned by another user
        with tmp_path() as path, mock.patch("os.geteuid", lambda: os.getuid() + 1):
            transport = FakeTransport(created())
            with self.assertRaises(ValueError):
                mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path)
            self.assertFalse(os.path.lexists(path))
        self.assertEqual(transport.calls, [])
        # readable by group or others but writable only by the owner is accepted
        for mode in (0o750, 0o755):
            with self.subTest(mode=oct(mode)), tmp_path() as path:
                os.chmod(os.path.dirname(path), mode)
                mint_client(FakeTransport(created())).run_keys.mint(**MINT_ARGS, secret_file=path)
                self.assertEqual(KeySource.from_file(path).reveal(), MINTED)

    def test_the_directory_checked_is_the_one_the_os_resolves(self) -> None:
        # `link/../run.key`: lexically the file sits next to `link`, but the OS follows the link first, so `..` is
        # the link target's parent. That directory is the one checked, both ways round.
        with tempfile.TemporaryDirectory() as tmp:
            private, shared = os.path.join(tmp, "private"), os.path.join(tmp, "shared")
            os.makedirs(os.path.join(private, "inner"), mode=0o700)
            os.makedirs(os.path.join(shared, "inner"), mode=0o700)
            os.chmod(shared, 0o777)
            os.symlink(os.path.join(shared, "inner"), os.path.join(private, "to-shared"))
            os.symlink(os.path.join(private, "inner"), os.path.join(shared, "to-private"))
            try:
                # lexically in `private`, but the OS puts the file in `shared`, which others can change: refused
                into_shared = os.path.join(private, "to-shared", "..", "run.key")
                transport = FakeTransport(created())
                with self.assertRaises(ValueError):
                    mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=into_shared)
                self.assertEqual(transport.calls, [])
                self.assertEqual(sorted(os.listdir(shared)), ["inner", "to-private"])
                # lexically in `shared`, but the OS puts the file in `private`: accepted, and written there
                into_private = os.path.join(shared, "to-private", "..", "run.key")
                mint_client(FakeTransport(created())).run_keys.mint(**MINT_ARGS, secret_file=into_private)
                self.assertEqual(KeySource.from_file(os.path.join(private, "run.key")).reveal(), MINTED)
                self.assertFalse(os.path.lexists(os.path.join(shared, "run.key")))
            finally:
                os.chmod(shared, 0o700)

    def test_the_file_is_created_and_synced_in_the_directory_that_was_checked(self) -> None:
        # the path's directory is replaced just after it was opened and checked: the file is still created in, and
        # the fsync still reaches, the directory that was checked. The path then names another file, so the key
        # is revoked and nothing is written.
        real_open, real_fsync = os.open, os.fsync
        with tempfile.TemporaryDirectory() as tmp:
            checked_dir, path = os.path.join(tmp, "d"), os.path.join(tmp, "d", "run.key")
            moved = os.path.join(tmp, "d.checked")
            os.mkdir(checked_dir, 0o700)
            checked: list[os.stat_result] = []
            synced: list[os.stat_result] = []

            def swapping_open(name: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
                fd = real_open(name, flags, mode, dir_fd=dir_fd)
                if flags & getattr(os, "O_DIRECTORY", 0) and not checked:
                    checked.append(os.fstat(fd))
                    os.rename(checked_dir, moved)
                    os.mkdir(checked_dir, 0o700)
                return fd

            def recording_fsync(fd: int) -> None:
                st = os.fstat(fd)
                if stat.S_ISDIR(st.st_mode):
                    synced.append(st)
                real_fsync(fd)

            transport = FakeTransport(created(), revoked())
            with mock.patch("os.open", swapping_open), mock.patch("os.fsync", recording_fsync):
                exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
            self.assertIsInstance(exc, RunKeyWriteError)
            self.assertEqual([c.method for c in transport.calls], ["POST", "DELETE"])
            self.assertEqual(os.listdir(checked_dir), [])
            self.assertEqual(os.path.getsize(os.path.join(moved, "run.key")), 0)
            self.assertEqual([(s.st_dev, s.st_ino) for s in synced], [(checked[0].st_dev, checked[0].st_ino)])

    def test_a_file_made_readable_while_in_flight(self) -> None:
        # mode 0644, same inode, while the POST is out: nothing is written
        with tmp_path() as path:
            exc, methods = self.mint_with(path, lambda: os.chmod(path, 0o644))
            self.assert_revoked(exc, methods)
            self.assertFalse(os.path.lexists(path))  # our file: removed

    def test_a_file_owned_by_another_by_the_write(self) -> None:
        real_fstat = os.fstat
        changed: list[bool] = []

        def fstat(fd: int) -> os.stat_result:
            st = real_fstat(fd)
            if not changed:
                return st
            fields = list(tuple(st)[:10])
            fields[4] = st.st_uid + 1  # st_uid
            return os.stat_result(fields)

        with tmp_path() as path, mock.patch("os.fstat", fstat):
            exc, methods = self.mint_with(path, lambda: changed.append(True))
            self.assert_revoked(exc, methods)

    def test_a_file_made_readable_between_the_write_and_the_fsync_is_wiped(self) -> None:
        real_fsync = os.fsync
        with tmp_path() as path:
            peek = path + ".peek"  # a second name for the same inode, to read it after the removal

            def loosen_then_sync(fd: int) -> None:
                if not stat.S_ISDIR(os.fstat(fd).st_mode) and not os.path.lexists(peek):
                    os.link(path, peek)
                    os.chmod(path, 0o644)
                real_fsync(fd)

            transport = FakeTransport(created(), revoked())
            with mock.patch("os.fsync", loosen_then_sync):
                exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
            self.assert_revoked(exc, [c.method for c in transport.calls])
            self.assertFalse(os.path.lexists(path))
            with open(peek, "rb") as f:
                self.assertEqual(f.read(), b"")  # the key written there was wiped

    def test_a_failed_mint_leaves_a_replaced_path_alone(self) -> None:
        # the identity check before a removal: the file at the path now is not the one this mint created
        with tmp_path() as path:
            def answer(call: Call) -> HttpResponse:
                os.unlink(path)
                with open(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
                    f.write("other\n")
                return error(400, "invalid_request")

            with self.assertRaises(JevlinError):
                mint_client(FakeTransport(answer)).run_keys.mint(**MINT_ARGS, secret_file=path)
            with open(path) as f:
                self.assertEqual(f.read(), "other\n")


class InterruptedDeliveryTests(unittest.TestCase):
    """An interrupt once a 201 with a readable id has arrived revokes the key (one DELETE),
    removes the file, and propagates with the outcome on it."""

    def interrupted_write(self, *after: Scripted) -> tuple[BaseException, list[str], bool]:
        def interrupt(fd: int, data: Any) -> int:
            raise KeyboardInterrupt

        with tmp_path() as path, outputs() as captured:
            transport = FakeTransport(created(), *after)
            with mock.patch("os.write", interrupt):
                exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
            left = os.path.lexists(path)
        self.assertIsInstance(exc, KeyboardInterrupt)
        text = rendered_with_locals(exc)
        self.assertIn("self = RunKeys(Client(base_url=", text)
        self.assertEqual(leaked(text + "".join(captured) + repr(exc.__context__)), [])
        return exc, [c.method for c in transport.calls], left

    def test_an_interrupt_at_the_first_write_revokes_and_propagates(self) -> None:
        # KeyboardInterrupt at the first file write
        exc, methods, left = self.interrupted_write(revoked())
        self.assertEqual((methods, left), (["POST", "DELETE"], False))
        self.assertIs(getattr(exc, "jevlin_run_key_revoked"), True)
        context = exc.__context__
        self.assertIsInstance(context, RunKeyWriteError)
        assert isinstance(context, RunKeyWriteError)
        self.assertEqual((context.run_key_id, context.revoked), (RUN_KEY_ID, True))

    def test_a_failed_revoke_is_recorded(self) -> None:
        exc, methods, left = self.interrupted_write(error(500, "internal"))
        self.assertEqual((methods, left), (["POST", "DELETE"], False))
        self.assertIs(getattr(exc, "jevlin_run_key_revoked"), False)

    def test_an_error_inside_the_revoke_is_recorded_as_unknown(self) -> None:
        def broken(call: Call) -> HttpResponse:
            raise RuntimeError("the transport broke")

        exc, methods, left = self.interrupted_write(broken)
        self.assertEqual((methods, left), (["POST", "DELETE"], False))
        self.assertIsNone(getattr(exc, "jevlin_run_key_revoked"))

    def test_an_interrupt_while_parsing_with_return_secret(self) -> None:
        def interrupt(*args: Any, **kwargs: Any) -> RunKeyInfo:
            raise KeyboardInterrupt

        transport = FakeTransport(created(), revoked())
        with mock.patch("jevlin.run_keys.parse_run_key", interrupt):
            exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, return_secret=True))
        self.assertIsInstance(exc, KeyboardInterrupt)
        self.assertEqual([c.method for c in transport.calls], ["POST", "DELETE"])
        self.assertIs(getattr(exc, "jevlin_run_key_revoked"), True)
        self.assertEqual(leaked(rendered_with_locals(exc)), [])

    def test_a_delete_that_raised_is_not_sent_again(self) -> None:
        # a mismatched 201 whose DELETE raises after it was sent: the cleanup that follows sends no second DELETE,
        # and the error that propagates is the DELETE's own, with an unknown outcome
        def broken(call: Call) -> HttpResponse:
            raise RuntimeError("the transport broke after sending")

        for to_file in (True, False):
            with self.subTest(to_file=to_file):
                with tmp_path() as path:
                    transport = FakeTransport(created(group_id="step-999"), broken)
                    where: dict[str, Any] = {"secret_file": path} if to_file else {"return_secret": True}
                    client = mint_client(transport)
                    exc = raised(lambda: client.run_keys.mint(**MINT_ARGS, **where))
                    self.assertFalse(os.path.lexists(path))
                self.assertIsInstance(exc, RuntimeError)
                self.assertEqual([c.method for c in transport.calls], ["POST", "DELETE"])
                self.assertIsNone(getattr(exc, "jevlin_run_key_revoked"))
                self.assertFalse(hasattr(exc, "jevlin_cleanup_error"))
                self.assertEqual(leaked(rendered_with_locals(exc)), [])

    def test_a_second_interrupt_in_the_cleanup_keeps_the_first(self) -> None:
        # an interrupt at the first write, then another inside the DELETE (or the file's removal): the first one
        # propagates, the file is still removed, and the second is named on it
        def interrupt_delete(call: Call) -> HttpResponse:
            raise KeyboardInterrupt("in the DELETE")

        exc, methods, left = self.interrupted_write(interrupt_delete)
        self.assertEqual(exc.args, ())
        self.assertEqual((methods, left), (["POST", "DELETE"], False))
        self.assertIsNone(getattr(exc, "jevlin_run_key_revoked"))
        self.assertEqual(getattr(exc, "jevlin_cleanup_error"), "KeyboardInterrupt")

        def interrupt_removal(*args: Any, **kwargs: Any) -> None:
            raise KeyboardInterrupt("in the removal")

        with mock.patch("jevlin.run_keys._unlink_if", interrupt_removal):
            exc, methods, _ = self.interrupted_write(revoked())
        self.assertEqual(exc.args, ())
        self.assertEqual(methods, ["POST", "DELETE"])
        self.assertIs(getattr(exc, "jevlin_run_key_revoked"), True)
        self.assertEqual(getattr(exc, "jevlin_cleanup_error"), "KeyboardInterrupt")

    def test_an_interrupt_in_the_credential_scan(self) -> None:
        # the scan of the 201 for both credentials: once the id has passed it, an interrupt revokes the key; before,
        # no DELETE is sent and the context says the key may be live. Either way the file goes and no frame keeps
        # the key.
        real_echoes = jevlin.run_keys.echoes_key
        rows: list[tuple[str, Callable[[object], bool], list[str], bool]] = [
            ("in the body scan, after the id was checked", lambda value: isinstance(value, dict), ["POST", "DELETE"], True),
            ("in the id's own scan", lambda value: value == RUN_KEY_ID, ["POST"], False),
        ]
        for name, at, expected, revoked_ in rows:
            with self.subTest(name):

                def echoes(value: object, key: str) -> bool:
                    if at(value):
                        raise KeyboardInterrupt
                    return real_echoes(value, key)

                with tmp_path() as path, outputs() as captured:
                    transport = FakeTransport(created(), revoked())
                    with mock.patch("jevlin.run_keys.echoes_key", echoes):
                        exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
                    left = os.path.lexists(path)
                self.assertIsInstance(exc, KeyboardInterrupt)
                self.assertEqual(([c.method for c in transport.calls], left), (expected, False))
                self.assertIs(getattr(exc, "jevlin_run_key_revoked"), revoked_)
                context = exc.__context__
                if revoked_:
                    self.assertIsInstance(context, RunKeyWriteError)
                else:
                    self.assertIsInstance(context, UnexpectedResponse)
                    self.assertIn("may be live", str(context))
                text = rendered_with_locals(exc)
                self.assertIn("self = RunKeys(Client(base_url=", text)
                self.assertEqual(leaked(text + "".join(captured)), [])

    def test_an_interrupt_before_the_201_sends_no_delete(self) -> None:
        # no readable id yet: the documented interrupted mint (the empty file stays)
        with tmp_path() as path:
            def interrupt(call: Call) -> HttpResponse:
                raise KeyboardInterrupt

            transport = FakeTransport(interrupt)
            exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
            self.assertTrue(os.path.lexists(path))
        self.assertIsInstance(exc, KeyboardInterrupt)
        self.assertEqual([c.method for c in transport.calls], ["POST"])
        self.assertFalse(hasattr(exc, "jevlin_run_key_revoked"))


class MintEchoTests(unittest.TestCase):
    """A 201 must describe the key that was asked for. On a mismatch nothing is written, one DELETE is sent,
    the file is removed and RunKeyMismatch names the field (never a value)."""

    def mismatch(self, to_file: bool, *answers: HttpResponse, **changes: Any) -> tuple[RunKeyMismatch, list[str], bool, list[str]]:
        with tmp_path() as path, outputs() as captured:
            transport = FakeTransport(*answers)
            where: dict[str, Any] = {"secret_file": path} if to_file else {"return_secret": True}
            exc = raised(lambda: mint_client(transport).run_keys.mint(**{**MINT_ARGS, **changes}, **where))
            left = os.path.lexists(path)
        self.assertIsInstance(exc, RunKeyMismatch)
        assert isinstance(exc, RunKeyMismatch)
        self.assertEqual(leaked(rendered_with_locals(exc) + "".join(captured)), [])
        return exc, [c.method for c in transport.calls], left, texts_of(exc)

    def test_a_201_at_another_cutoff_is_revoked_and_raises(self) -> None:
        # minted for 2026-03-01, the 201 says 2026-06-01
        for to_file in (True, False):
            with self.subTest(to_file=to_file):
                exc, methods, left, texts = self.mismatch(to_file, created(as_of="2026-06-01T00:00:00Z"), revoked())
                self.assertEqual((exc.run_key_id, exc.revoked, exc.field), (RUN_KEY_ID, True, "as_of"))
                self.assertEqual((methods, left), (["POST", "DELETE"], False))
                self.assertIn("field=as_of", str(exc))
                for text in texts:
                    self.assertNotIn("2026-06-01", text)  # the field's name only, never a value

    def test_each_compared_field(self) -> None:
        rows: list[tuple[str, dict[str, Any]]] = [
            ("as_of", {"as_of": "2026-03-01T00:00:01Z"}),
            ("expires_at", {"expires_at": "2026-12-21T00:00:01Z"}),
            ("expires_at", {"expires_at": "2026-12-20T23:59:59Z"}),
            ("budget.searches", {"budget": {"searches": 1000000, "reads": 100, "spend_micros": 2000000}}),
            ("budget.reads", {"budget": {"searches": 200, "reads": None, "spend_micros": 2000000}}),
            ("budget.spend_micros", {"budget": {"searches": 200, "reads": 100, "spend_micros": 2000001}}),
            ("budget.searches", {"budget": None}),
            ("scopes", {"scopes": ["search"]}),
            ("scopes", {"scopes": None}),
            ("group_id", {"group_id": "other-group"}),
            ("group_id", {"group_id": None}),
        ]
        for field, changes in rows:
            with self.subTest(field=field, changes=changes):
                exc, methods, left, _ = self.mismatch(True, created(**changes), revoked())
                self.assertEqual((exc.field, exc.revoked, methods, left), (field, True, ["POST", "DELETE"], False))

    def test_a_failed_revoke_says_so(self) -> None:
        exc, methods, left, _ = self.mismatch(True, created(group_id="other-group"), error(500, "internal"))
        self.assertEqual((exc.field, exc.revoked, methods, left), ("group_id", False, ["POST", "DELETE"], False))
        self.assertIn("revoked=false", str(exc))

    def test_an_expiry_echo_with_a_sub_second_part_is_a_mismatch(self) -> None:
        # a nanosecond past the request is not truncated away
        for echo in ("2026-12-21T01:00:00.000000001+01:00", "2026-12-21T00:00:00.5Z", "2026-12-21T00:00:00.000001Z"):
            with self.subTest(echo=echo):
                exc, methods, left, _ = self.mismatch(True, created(expires_at=echo), revoked())
                self.assertEqual((exc.field, methods, left), ("expires_at", ["POST", "DELETE"], False))
        # the same instant at another offset, or with a zero fraction, matches
        for echo in ("2026-12-21T01:00:00+01:00", "2026-12-21T00:00:00.000000000Z"):
            with self.subTest(echo=echo):
                transport = FakeTransport(created(expires_at=echo))
                mint_client(transport).run_keys.mint(**MINT_ARGS, return_secret=True)
                self.assertEqual([c.method for c in transport.calls], ["POST"])

    def test_what_is_not_compared_or_matches(self) -> None:
        rows: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
            ("the same instants with a zero fraction", {}, {"as_of": "2026-03-01T00:00:00.000Z", "expires_at": "2026-12-21T00:00:00.000Z"}),
            ("scopes in another order", {}, {"scopes": ["read", "search"]}),
            ("another label", {}, {"label": "another label"}),
            ("a budget field not sent", {"budget": {"searches": 200}}, {"budget": {"searches": 200, "reads": 5}}),
            ("scopes and group_id not sent", {"scopes": None, "group_id": None}, {"scopes": ["search", "read"], "group_id": "default"}),
        ]
        for name, args, changes in rows:
            with self.subTest(name):
                with tmp_path() as path:
                    transport = FakeTransport(created(**changes))
                    mint_client(transport).run_keys.mint(**{**MINT_ARGS, **args}, secret_file=path)
                    self.assertEqual(KeySource.from_file(path).reveal(), MINTED)
                self.assertEqual([c.method for c in transport.calls], ["POST"])


class EchoedKeyTests(unittest.TestCase):
    """The minted key echoed anywhere else in its own 201 takes the bad-201 path, and nothing raised or
    returned holds it."""

    def test_the_key_echoed_in_another_field_is_revoked_and_raises(self) -> None:
        def body_with(**changes: Any) -> dict[str, object]:
            return created_body(**changes)

        rows: list[tuple[str, Callable[[], HttpResponse]]] = [
            ("request_id in the body", lambda: respond(201, body_with(request_id=MINTED))),
            ("X-Request-Id header", lambda: respond(201, created_body(), {"X-Request-Id": MINTED})),
            ("label", lambda: created(label=MINTED)),
            ("parent_key_id", lambda: created(parent_key_id=MINTED)),
            ("a label that contains it", lambda: created(label=f"run {MINTED} 7")),
            ("a nested string", lambda: created(notes={"deep": [{"x": MINTED}]})),
            ("an object key", lambda: created(notes={MINTED: 1})),
        ]
        for name, make in rows:
            for to_file in (True, False):
                with self.subTest(name, to_file=to_file):
                    with tmp_path() as path, outputs() as captured:
                        transport = FakeTransport(make(), revoked())
                        where: dict[str, Any] = {"secret_file": path} if to_file else {"return_secret": True}
                        exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, **where))
                        self.assertFalse(os.path.lexists(path))
                    self.assertIsInstance(exc, RunKeyWriteError)
                    assert isinstance(exc, RunKeyWriteError)
                    self.assertEqual((exc.run_key_id, exc.revoked), (RUN_KEY_ID, True))
                    self.assertEqual([c.method for c in transport.calls], ["POST", "DELETE"])
                    self.assertIsNone(exc.__context__)
                    self.assertIsNone(exc.__cause__)
                    rendered = rendered_with_locals(exc)
                    self.assertIn("self = RunKeys(Client(base_url=", rendered)  # the locals really were rendered
                    self.assertEqual(leaked(rendered + "".join(texts_of(exc)) + "".join(captured)), [])

    def test_the_clients_own_key_in_the_201_is_revoked_and_raises(self) -> None:
        # the trainer's key echoed in the 201, in any case, takes the bad-201 path
        rows: list[tuple[str, Callable[[], HttpResponse]]] = [
            ("parent_key_id", lambda: created(parent_key_id=MINTING)),
            ("label", lambda: created(label=f"by {MINTING}")),
            ("label, upper case", lambda: created(label=MINTING.upper())),
            ("request_id in the body", lambda: respond(201, created_body(request_id=MINTING))),
            ("X-Request-Id, another case", lambda: respond(201, created_body(), {"X-Request-Id": MINTING.swapcase()})),
            ("a nested string", lambda: created(notes={"deep": [MINTING]})),
            ("the key field is the client's key", lambda: created(key=MINTING)),
            # usable as a minted key, and not an exact copy, so the response scrub leaves it: the custody scan finds it
            ("the key field is the client's key, partly in another case", lambda: created(key=MINTING[:-4] + MINTING[-4:].upper())),
        ]
        for name, make in rows:
            for to_file in (True, False):
                with self.subTest(name, to_file=to_file):
                    with tmp_path() as path, outputs() as captured:
                        transport = FakeTransport(make(), revoked())
                        where: dict[str, Any] = {"secret_file": path} if to_file else {"return_secret": True}
                        exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, **where))
                        self.assertFalse(os.path.lexists(path))
                    self.assertIsInstance(exc, RunKeyWriteError)
                    assert isinstance(exc, RunKeyWriteError)
                    self.assertEqual((exc.run_key_id, exc.revoked), (RUN_KEY_ID, True))
                    self.assertEqual([c.method for c in transport.calls], ["POST", "DELETE"])
                    self.assertEqual(transport.calls[1].url, f"{BASE_URL}/v1/run-keys/{RUN_KEY_ID}")
                    rendered = rendered_with_locals(exc)
                    self.assertIn("self = RunKeys(Client(base_url=", rendered)
                    self.assertEqual(leaked(rendered + "".join(texts_of(exc)) + "".join(captured)), [])

    def test_an_id_that_holds_the_clients_key_sends_no_delete(self) -> None:
        # the id echoes the trainer's key and another field mismatches. No DELETE goes out
        # (its URL would carry the key), and no error text or debug log holds it
        for run_key_id in (MINTING, f"x{MINTING}", MINTING.upper()):
            with self.subTest(run_key_id=run_key_id[:4]):
                with tmp_path() as path, outputs() as captured:
                    transport = FakeTransport(respond(201, {**created_body(group_id="other-group"), "id": run_key_id}))
                    exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
                    self.assertFalse(os.path.lexists(path))
                self.assertIsInstance(exc, UnexpectedResponse)
                self.assertIn("a key was minted without a readable id: check run_keys.list()", str(exc))
                self.assertEqual([c.method for c in transport.calls], ["POST"])
                self.assertEqual(leaked(rendered_with_locals(exc) + "".join(texts_of(exc)) + "".join(captured)), [])

    def test_an_id_that_holds_the_key_sends_no_delete(self) -> None:
        # the key would travel in the DELETE's URL: no readable id instead
        with tmp_path() as path:
            transport = FakeTransport(respond(201, {**created_body(), "id": MINTED}))
            exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
            self.assertFalse(os.path.lexists(path))
        self.assertIsInstance(exc, UnexpectedResponse)
        self.assertIn("a key was minted without a readable id", str(exc))
        self.assertEqual([c.method for c in transport.calls], ["POST"])
        self.assertEqual(leaked(rendered_with_locals(exc) + "".join(texts_of(exc))), [])

    def test_a_request_id_echo_is_dropped_from_a_no_id_error(self) -> None:
        def no_id(**changes: Any) -> dict[str, object]:
            return {k: v for k, v in created_body(**changes).items() if k != "id"}

        # each transport is built here, so the lambda's frame holds no answer (FakeTransport's repr shows none)
        rows: list[tuple[str, Callable[[], HttpResponse]]] = [
            ("body", lambda: respond(201, no_id(request_id=MINTED))),
            ("header", lambda: respond(201, no_id(), {"X-Request-Id": MINTED})),
        ]
        for name, make in rows:
            with self.subTest(name):
                transport = FakeTransport(make())
                exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, return_secret=True))
                self.assertIsInstance(exc, UnexpectedResponse)
                assert isinstance(exc, UnexpectedResponse)
                self.assertIsNone(exc.request_id)
                self.assertEqual(leaked(rendered_with_locals(exc) + "".join(texts_of(exc))), [])

    def test_a_clean_201_keeps_its_request_id(self) -> None:
        result = mint_client(FakeTransport(respond(201, created_body(request_id="req-1")))).run_keys.mint(**MINT_ARGS, return_secret=True)
        self.assertEqual(result.info.id, RUN_KEY_ID)


class LongKeyFileTests(unittest.TestCase):
    """A key of 4096 characters, minted to a file, can be read back."""

    def test_a_4096_character_key_round_trips(self) -> None:
        longest = "sr-" + "x" * 4093
        with tmp_path() as path:
            mint_client(FakeTransport(created(key=longest))).run_keys.mint(**MINT_ARGS, secret_file=path)
            self.assertEqual(os.path.getsize(path), 4097)
            self.assertEqual(KeySource.from_file(path).reveal(), longest)

    def test_the_reader_takes_one_line_ending_and_no_more(self) -> None:
        longest = "sr-" + "x" * 4093
        rows: list[tuple[bytes, bool]] = [
            (longest.encode(), True),
            (longest.encode() + b"\n", True),
            (longest.encode() + b"\r\n", True),
            (longest.encode() + b"\n\n", False),
            (longest.encode() + b" \n", False),
            ((longest + "y").encode() + b"\n", False),
        ]
        for content, ok_ in rows:
            with self.subTest(size=len(content), tail=content[-2:]):
                with tmp_path() as path:
                    with open(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                        f.write(content)
                    if ok_:
                        self.assertEqual(KeySource.from_file(path).reveal(), longest)
                    else:
                        with self.assertRaises(ConfigError):
                            KeySource.from_file(path)


class EdgeCaseTests(unittest.TestCase):
    """The 201s whose secret cannot be delivered, and an interrupted mint."""

    def test_a_201_with_an_unusable_key_is_revoked_and_raises(self) -> None:
        keys: list[object] = [
            "not-a-run-key", "sr-has space", "sr-\u00e9", "sr-" + "x" * 4094, "SR-upper", 12345, None,
            "sr-", "sr-" + "x" * 15, "sr-" + "x" * 14 + " y",  # a bare or short prefix is no minted key
        ]
        for key in keys:
            for to_file in (True, False):
                with self.subTest(key=repr(key)[:20], to_file=to_file):
                    with tmp_path() as path:
                        transport = FakeTransport(created(key=key), revoked())
                        where: dict[str, Any] = {"secret_file": path} if to_file else {"return_secret": True}
                        with self.assertRaises(RunKeyWriteError) as cm:
                            mint_client(transport).run_keys.mint(**MINT_ARGS, **where)
                        self.assertFalse(os.path.lexists(path))
                    self.assertEqual((cm.exception.run_key_id, cm.exception.revoked), (RUN_KEY_ID, True))
                    self.assertEqual([c.method for c in transport.calls], ["POST", "DELETE"])
        # the shortest minted key: `sr-` and 16 characters
        shortest = "sr-" + "x" * 16
        minted = mint_client(FakeTransport(created(key=shortest))).run_keys.mint(**MINT_ARGS, return_secret=True)
        assert minted.secret is not None
        self.assertEqual(minted.secret.reveal(), shortest)
        # no key field at all is the same
        body = created_body()
        del body["key"]
        transport = FakeTransport(respond(201, body), revoked())
        with self.assertRaises(RunKeyWriteError):
            mint_client(transport).run_keys.mint(**MINT_ARGS, return_secret=True)
        self.assertEqual([c.method for c in transport.calls], ["POST", "DELETE"])

    def test_a_201_without_a_readable_id_sends_no_delete(self) -> None:
        bodies: list[dict[str, object]] = []
        for bad_id in (None, "", "a/b", "x" * 129, 7, ".", ".."):  # a dot segment would name another path
            body = created_body()
            if bad_id is None:
                del body["id"]
            else:
                body["id"] = bad_id
            bodies.append(body)
        for body in bodies:
            with self.subTest(id=repr(body.get("id"))[:20]):
                with tmp_path() as path, outputs() as captured:
                    transport = FakeTransport(respond(201, body))
                    exc = raised(lambda: mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path))
                    self.assertFalse(os.path.lexists(path))
                self.assertIsInstance(exc, UnexpectedResponse)
                self.assertIn("a key was minted without a readable id: check run_keys.list()", str(exc))
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(leaked("\n".join(captured + texts_of(exc) + [rendered_with_locals(exc)])), [])

    def test_an_interrupted_mint_leaves_an_empty_private_file_that_a_rerun_refuses(self) -> None:
        with tmp_path() as path:
            with self.assertRaises(RuntimeError):  # the process "dies" while the request is in flight
                mint_client(FakeTransport(RuntimeError("interrupted"))).run_keys.mint(**MINT_ARGS, secret_file=path)
            st = os.lstat(path)
            self.assertEqual(st.st_size, 0)
            if POSIX:
                self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
            transport = FakeTransport(created())
            with self.assertRaises(ConfigError):
                mint_client(transport).run_keys.mint(**MINT_ARGS, secret_file=path)
            self.assertEqual(transport.calls, [])
            os.unlink(path)  # once removed, a mint to that path works
            result = mint_client(FakeTransport(created())).run_keys.mint(**MINT_ARGS, secret_file=path)
            self.assertIsInstance(result, MintResult)

    def test_a_201_that_is_not_json_says_a_key_was_minted(self) -> None:
        for resp in (HttpResponse(status=201, body=b"not json"), HttpResponse(status=201, error="body too large")):
            with self.subTest(error=resp.error):
                transport = FakeTransport(resp)
                with self.assertRaises(UnexpectedResponse) as cm:
                    mint_client(transport).run_keys.mint(**MINT_ARGS, return_secret=True)
                self.assertIn("a key was minted without a readable id", str(cm.exception))
                self.assertEqual(len(transport.calls), 1)

    def test_a_malformed_201_whose_revocation_fails_says_so(self) -> None:
        transport = FakeTransport(created(active="yes"), error(500, "internal"))
        with self.assertRaises(UnexpectedResponse) as cm:
            mint_client(transport).run_keys.mint(**MINT_ARGS, return_secret=True)
        self.assertIn("revoking it failed: check run_keys.list()", str(cm.exception))
        self.assertEqual([c.method for c in transport.calls], ["POST", "DELETE"])


if __name__ == "__main__":
    unittest.main()
