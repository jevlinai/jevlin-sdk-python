"""scripts/check_hygiene.py and the rules it shares with check_dist.py: one row per class, and the whole tree."""
import contextlib
import importlib
import importlib.util
import io
import pathlib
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

    def test_the_shipped_hash_set_has_six_entries(self) -> None:
        self.assertEqual(len(rules.NAME_HASHES), 6)
        for h in rules.NAME_HASHES:
            self.assertRegex(h, r"^[0-9a-f]{64}$")

    def test_hashed_names_match_in_every_spelling_and_embedding(self) -> None:
        with mock.patch.object(rules, "NAME_HASHES", frozenset({rules.name_hash(INVENTED)})):
            for line in (
                "internal-example.test",
                "INTERNAL-EXAMPLE.TEST",
                "internal_example_test",
                "Internal Example Test",
                "internal.example.test",
                "api.internal-example.test:8443/x",
                "/srv/internal_example_test/data",
                "edge-api.internal-example.test",
            ):
                with self.subTest(line=line):
                    self.assertEqual(classes(line), ["internal name"])
            for line in ("internal example", "example test", "internalexample.test", "an internal test of the example"):
                with self.subTest(line=line):
                    self.assertEqual(classes(line), [])

    def test_the_name_hash_is_over_the_space_joined_normal_form(self) -> None:
        self.assertEqual(rules.normal_form("Internal-Example_Test"), "internal example test")
        self.assertEqual(rules.name_hash("A.B-c"), rules.name_hash("a b c"))
        self.assertNotEqual(rules.name_hash("a b"), rules.name_hash("ab"))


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

    def test_the_hash_helper_prints_the_hash_of_the_normal_form(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(hygiene.main(["x", "--hash", INVENTED]), 0)
        self.assertEqual(out.getvalue().strip(), rules.name_hash(INVENTED))


class TreeTests(unittest.TestCase):
    def test_the_whole_tracked_tree_passes(self) -> None:
        names: list[str] = hygiene.tracked_files(ROOT)
        self.assertIn("scripts/check_hygiene.py", names)
        self.assertIn("scripts/_rules.py", names)
        self.assertEqual(hygiene.scan(ROOT, names), [])


if __name__ == "__main__":
    unittest.main()
