"""scripts/check_hygiene.py and the rules it shares with check_dist.py: one row per class, and the whole tree."""
import contextlib
import importlib
import importlib.util
import io
import pathlib
import re
import sys
import tempfile
import unittest
from typing import Any
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
rules: Any = importlib.import_module("_rules")
hygiene: Any = importlib.import_module("check_hygiene")
INVENTED = "internal-example.test"  # an invented stand-in: the refused names are never written in the tests


def classes(line: str) -> list[str]:
    result: list[str] = rules.tree_classes(line)
    return result


class RuleRowTests(unittest.TestCase):
    def test_local_paths(self) -> None:
        for line in ("/" + "Users/x/y", "at /" + "home/x", "C:" + "\\Users\\x", "c:" + "\\\\Users\\\\x", "~/.config" + "/x"):
            with self.subTest(line=line):
                self.assertEqual(classes(line), ["local path"])

    def test_key_shapes_and_the_one_sentinel(self) -> None:
        self.assertEqual(classes("key " + "sr-" + "abcdef1234"), ["key shape"])
        self.assertEqual(classes("key " + "sk-" + "abcdefghij12"), ["key shape"])
        self.assertEqual(classes("-----BEGIN " + "PRIVATE KEY-----"), ["key shape"])
        self.assertEqual(classes('SENTINEL = "' + rules.SENTINEL_KEY + '"'), [])
        self.assertEqual(classes("sr-" + "SENTINELKEY-0f3a9c51d3"), ["key shape"])

    def test_email_addresses_are_refused_except_a_noreply_one_in_a_workflow(self) -> None:
        address = "someone" + "@" + "mail-example.test"
        self.assertEqual(classes("contact " + address), ["email address"])
        self.assertEqual(classes("Name <" + address + ">"), ["email address"])
        self.assertEqual(classes("a b"), [])
        noreply = "12345+bot" + "@" + "users.noreply.github.com"
        self.assertEqual(classes(noreply), ["email address"])
        self.assertEqual(rules.tree_classes("email: " + noreply, workflow=True), [])
        self.assertEqual(rules.tree_classes("email: " + address, workflow=True), ["email address"])
        with mock.patch.object(rules, "ALLOWED_EMAIL_DOMAINS", frozenset({"mail-example.test"})):
            self.assertEqual(classes(address), [])

    def test_the_hashed_name_class_is_gone(self) -> None:
        for attr in ("NAME_HASHES", "name_hash", "hashed_name_hit", "normal_form"):
            self.assertFalse(hasattr(rules, attr), attr)
        for path in sorted((ROOT / "scripts").glob("*.py")):
            self.assertIsNone(re.search(r"[0-9a-fA-F]{64}", path.read_text(encoding="utf-8")), path.name)

    def test_the_jevlinai_path_check_still_refuses_in_ship_class(self) -> None:
        self.assertEqual(rules.ship_class("jevlinai/" + "other-project"), "internal name")


class ScanTests(unittest.TestCase):
    def test_findings_name_file_line_and_class_but_never_the_match(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            secret = "sr-" + "abcdef1234"
            (root / "a.py").write_text(f"ok\nkey = '{secret}'\n# see /" + "home/x\n", encoding="utf-8")
            (root / "blob.bin").write_bytes(b"\xff\xfe\x00")
            findings: list[str] = hygiene.scan(root, ["a.py", "blob.bin"])
        self.assertEqual(findings, ["a.py:2: key shape", "a.py:3: local path", "blob.bin: binary file"])
        self.assertFalse(any(secret in f for f in findings))

    def test_a_refused_file_name_is_not_printed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            name = "sr-" + "abcdef1234.txt"
            (root / name).write_text("fine\n", encoding="utf-8")
            findings: list[str] = hygiene.scan(root, [name])
        self.assertEqual(findings, ["<file #1>: file name: key shape"])

    def test_the_hash_mode_is_unknown_usage(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertNotEqual(hygiene.main(["x", "--hash", INVENTED]), 0)


class TreeTests(unittest.TestCase):
    def test_the_whole_tracked_tree_passes(self) -> None:
        names: list[str] = hygiene.tracked_files(ROOT)
        self.assertIn("scripts/check_hygiene.py", names)
        self.assertIn("scripts/_rules.py", names)
        self.assertEqual(hygiene.scan(ROOT, names), [])


if __name__ == "__main__":
    unittest.main()
