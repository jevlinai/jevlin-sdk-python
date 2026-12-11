"""Key files and environment variables."""
import functools
import os
import pathlib
import tempfile
import sys
import traceback
import unittest
from collections.abc import Callable
from unittest import mock

from jevlin import ConfigError, KeySource, Secret
from tests.fakes import SENTINEL, has_part

BOM = "﻿"
# a key with one character outside printable ASCII, or a space: each is refused wherever a key comes from
BAD_KEYS = (
    ("a byte-order mark inside", SENTINEL[:6] + BOM + SENTINEL[6:]),
    ("a typographic quote", SENTINEL + "’"),
    ("an accented letter", SENTINEL[:6] + "é" + SENTINEL[6:]),
    ("a space inside", SENTINEL[:6] + " " + SENTINEL[6:]),
    ("a no-break space inside", SENTINEL[:6] + " " + SENTINEL[6:]),
    ("a control character", SENTINEL + "\x7f"),
)

SECRET_BAD_KEYS = BAD_KEYS + (("a leading byte-order mark", BOM + SENTINEL), ("surrounding space", " " + SENTINEL))


def secret_at(index: int) -> Secret:
    return Secret(SECRET_BAD_KEYS[index][1])


def caught(call: Callable[[], object]) -> BaseException:
    try:
        call()
    except BaseException as e:  # noqa: BLE001
        return e
    raise AssertionError("expected an exception")


def every_text(exc: BaseException) -> str:
    """str, repr, args, the plain traceback and the traceback with each frame's locals."""
    with_locals = traceback.TracebackException(type(exc), exc, exc.__traceback__, capture_locals=True)
    return "\n".join(
        [str(exc), repr(exc), repr(exc.args), "".join(traceback.format_exception(exc)), "".join(with_locals.format())]
    )


class KeyFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)

    def write(self, name: str, text: str, mode: int = 0o600) -> pathlib.Path:
        p = self.dir / name
        p.write_text(text, encoding="utf-8")
        os.chmod(p, mode)
        return p

    def write_bytes(self, name: str, data: bytes) -> pathlib.Path:
        p = self.dir / name
        p.write_bytes(data)
        os.chmod(p, 0o600)
        return p

    def test_a_0600_one_line_file_is_accepted(self) -> None:
        for text in (SENTINEL, SENTINEL + "\n", "  " + SENTINEL + " \r\n"):
            with self.subTest(text=repr(text[:3])):
                secret = KeySource.from_file(self.write("k", text))
                self.assertIsInstance(secret, Secret)
                self.assertEqual(secret.reveal(), SENTINEL)

    def test_a_file_saved_with_a_byte_order_mark_gives_the_key_without_it(self) -> None:
        for data in (b"\xef\xbb\xbf" + SENTINEL.encode() + b"\r\n", b"\xef\xbb\xbf" + SENTINEL.encode()):
            with self.subTest(data=data[-2:]):
                self.assertEqual(KeySource.from_file(self.write_bytes("k", data)).reveal(), SENTINEL)
        # only one leading mark is dropped: a second one is part of the value, and refused
        with self.assertRaises(ConfigError):
            KeySource.from_file(self.write_bytes("k2", b"\xef\xbb\xbf\xef\xbb\xbf" + SENTINEL.encode()))

    def test_a_key_outside_printable_ascii_is_refused_without_echoing_it(self) -> None:
        for name, key in BAD_KEYS:
            with self.subTest(name):
                path = self.write("k", key + "\n")
                exc = caught(lambda: KeySource.from_file(path))
                self.assertIsInstance(exc, ConfigError)
                self.assertFalse(has_part(every_text(exc)))

    @unittest.skipIf(sys.platform == "win32", "Windows has no group or other mode bits, and the check is skipped there")
    def test_group_or_other_bits_are_refused(self) -> None:
        for mode in (0o640, 0o604, 0o644, 0o777, 0o660, 0o601):
            with self.subTest(mode=oct(mode)):
                with self.assertRaises(ConfigError) as cm:
                    KeySource.from_file(self.write("k", SENTINEL, mode))
                self.assertNotIn(SENTINEL, str(cm.exception))

    def test_a_symlink_is_refused(self) -> None:
        real = self.write("real", SENTINEL)
        link = self.dir / "link"
        link.symlink_to(real)
        with self.assertRaises(ConfigError):
            KeySource.from_file(link)

    def test_a_directory_is_refused(self) -> None:
        with self.assertRaises(ConfigError):
            KeySource.from_file(self.dir)

    def test_a_fifo_is_refused(self) -> None:
        if sys.platform == "win32":
            self.skipTest("FIFOs are POSIX only")
        fifo = self.dir / "fifo"
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(ConfigError):
            KeySource.from_file(fifo)

    def test_bad_shapes_are_refused_without_echoing_the_key(self) -> None:
        for name, text in (
            ("two lines", SENTINEL + "\n" + SENTINEL + "\n"),
            ("inner space", "sr-" + "SENTINEL KEY"),
            ("empty", ""),
            ("blank", "  \n"),
        ):
            with self.subTest(name):
                with self.assertRaises(ConfigError) as cm:
                    KeySource.from_file(self.write("k", text))
                self.assertNotIn("SENTINEL", str(cm.exception))

    def test_a_key_file_over_4_kib_is_refused_even_if_the_key_in_it_is_short(self) -> None:
        # the key, then whitespace that takes the file past 4096 bytes: the size cap alone refuses it
        with self.assertRaises(ConfigError):
            KeySource.from_file(self.write("k", SENTINEL + "\n" + " " * 4096))
        with self.assertRaises(ConfigError):
            KeySource.from_file(self.write("k", "a" * 5000))
        self.assertEqual(KeySource.from_file(self.write("k", SENTINEL + " " * (4096 - len(SENTINEL)))).reveal(), SENTINEL)

    def test_a_missing_file_is_refused(self) -> None:
        with self.assertRaises(ConfigError):
            KeySource.from_file(self.dir / "absent")

    def test_the_error_never_names_the_path(self) -> None:
        for path in (self.dir / "absent-path-name", self.dir):
            with self.subTest(path=path.name):
                with self.assertRaises(ConfigError) as cm:
                    KeySource.from_file(path)
                self.assertNotIn(str(path), str(cm.exception))
                self.assertNotIn(path.name, str(cm.exception))

    def test_a_key_passed_as_the_path_is_not_echoed(self) -> None:
        exc = caught(lambda: KeySource.from_file(SENTINEL))
        self.assertIsInstance(exc, ConfigError)
        self.assertFalse(has_part(every_text(exc)))

    @unittest.skipIf(sys.platform == "win32", "the refusing half needs POSIX mode bits")
    def test_the_mode_check_is_skipped_on_windows_only(self) -> None:
        p = self.write("k", SENTINEL, 0o644)
        with mock.patch("jevlin.keys._IS_WINDOWS", True):
            self.assertEqual(KeySource.from_file(p).reveal(), SENTINEL)
        with self.assertRaises(ConfigError):
            KeySource.from_file(p)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_on_windows_a_key_file_is_read_whatever_its_mode(self) -> None:
        self.assertEqual(KeySource.from_file(self.write("k", SENTINEL, 0o644)).reveal(), SENTINEL)

    def test_a_ctrl_z_byte_is_part_of_the_file_on_every_platform(self) -> None:
        # read in text mode on Windows, the file would end at the Ctrl-Z and the key before it would be accepted
        with self.assertRaises(ConfigError):
            KeySource.from_file(self.write_bytes("k", SENTINEL.encode() + b"\x1a" + b"rest"))

    def test_str_paths_work(self) -> None:
        self.assertEqual(KeySource.from_file(str(self.write("k", SENTINEL))).reveal(), SENTINEL)


class KeyEnvTests(unittest.TestCase):
    def test_unset_empty_and_inner_space_are_refused(self) -> None:
        for env in ({}, {"JEVLIN_API_KEY": ""}, {"JEVLIN_API_KEY": "   "}, {"JEVLIN_API_KEY": "a b"}):
            with self.subTest(env=sorted(env)):
                with self.assertRaises(ConfigError) as cm:
                    KeySource.from_env(environ=env)
                self.assertNotIn("JEVLIN_API_KEY", str(cm.exception))
                self.assertNotIn("a b", str(cm.exception))

    def test_surrounding_whitespace_is_stripped(self) -> None:
        secret = KeySource.from_env(environ={"JEVLIN_API_KEY": " sr-X \n"})
        self.assertEqual(secret.reveal(), "sr-X")

    def test_a_named_variable_and_the_real_environment(self) -> None:
        with mock.patch.dict(os.environ, {"JEVLIN_TEST_KEY_VAR": SENTINEL}):
            self.assertEqual(KeySource.from_env("JEVLIN_TEST_KEY_VAR").reveal(), SENTINEL)

    def test_a_key_outside_printable_ascii_is_refused_without_echoing_it(self) -> None:
        # the value is only in the environment, so no frame of the test holds it either
        for name, key in BAD_KEYS + (("a leading byte-order mark", BOM + SENTINEL),):
            with self.subTest(name):
                with mock.patch.dict(os.environ, {"JEVLIN_TEST_BAD_KEY": key}):
                    exc = caught(lambda: KeySource.from_env("JEVLIN_TEST_BAD_KEY"))
                self.assertIsInstance(exc, ConfigError)
                self.assertFalse(has_part(every_text(exc)))

    def test_a_key_passed_as_the_name_is_refused_without_echoing_it(self) -> None:
        with mock.patch.dict(os.environ, {"JEVLIN_API_KEY": SENTINEL}):
            exc = caught(lambda: KeySource.from_env(os.environ["JEVLIN_API_KEY"]))
        self.assertIsInstance(exc, ConfigError)
        self.assertFalse(has_part(every_text(exc)))

    def test_a_key_shaped_like_a_variable_name_is_not_echoed_either(self) -> None:
        # passes the name rule, is not set: the text still names no variable
        exc = caught(lambda: KeySource.from_env("SENTINELKEY_0f3a9c51d2", environ={}))
        self.assertIsInstance(exc, ConfigError)
        self.assertNotIn("SENTINELKEY", str(exc) + repr(exc) + repr(exc.args))

    def test_names_that_are_not_variable_names_are_refused(self) -> None:
        # each bad name is set, so only the name rule can refuse it
        for name in ("", "1ABC", "A-B", "A B", "A=B", "JEVLIN-KEY", "A" * 129):
            with self.subTest(name=name[:12]):
                with self.assertRaises(ConfigError) as cm:
                    KeySource.from_env(name, environ={name: "x"})
                self.assertIn("variable name", str(cm.exception))
        not_strings: list[object] = [5, None, b"A"]
        for odd in not_strings:
            with self.subTest(name=repr(odd)):
                with self.assertRaises(ConfigError):
                    KeySource.from_env(odd, environ={"A": "x"})  # type: ignore[arg-type]
        self.assertEqual(KeySource.from_env("_A1", environ={"_A1": "k"}).reveal(), "k")


class SecretTests(unittest.TestCase):
    def test_a_secret_holds_printable_ascii_only(self) -> None:
        for i, (name, _) in enumerate(SECRET_BAD_KEYS):
            with self.subTest(name):
                exc = caught(functools.partial(secret_at, i))  # the frame's own locals: an index
                self.assertIsInstance(exc, ConfigError)
                self.assertFalse(has_part(every_text(exc)))

    def test_length_and_type(self) -> None:
        self.assertEqual(Secret("!" * 4096).reveal(), "!" * 4096)
        bad: list[object] = ["", "a" * 4097, None, b"sr-x", 5]
        for value in bad:
            with self.subTest(value=repr(value)[:8]):
                with self.assertRaises(ConfigError):
                    Secret(value)  # type: ignore[arg-type]
        with self.assertRaises(ConfigError):
            KeySource.from_env(environ={"JEVLIN_API_KEY": "a" * 4097})


if __name__ == "__main__":
    unittest.main()
