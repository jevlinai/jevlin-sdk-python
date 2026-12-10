"""The numbers the README states are the numbers in the code."""
import inspect
import pathlib
import re
import unittest

from jevlin import Client, RetryPolicy
from jevlin.transport import MAX_BODY_BYTES

README = (pathlib.Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")


class ReadmeNumbersTests(unittest.TestCase):
    def test_retry_defaults(self) -> None:
        m = re.search(r"up to (\d+) s for one `Retry-After` and (\d+) s in total per call", README)
        self.assertIsNotNone(m)
        assert m is not None
        policy = RetryPolicy()
        self.assertEqual((float(m.group(1)), float(m.group(2))), (policy.max_retry_after_s, policy.max_total_wait_s))

    def test_backoff_schedule(self) -> None:
        m = re.search(r"backs off ((?:\d+, )+)then (\d+) s", README)
        self.assertIsNotNone(m)
        assert m is not None
        stated = [float(x) for x in m.group(1).replace(" ", "").strip(",").split(",")] + [float(m.group(2))]
        policy = RetryPolicy()
        self.assertEqual(stated, [policy.step(n) for n in range(1, 6)])

    def test_timeout_and_body_cap(self) -> None:
        m = re.search(r"Each attempt is cut at `timeout_s` \((\d+) s by default\), from opening the connection to the last byte", README)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual(float(m.group(1)), float(inspect.signature(Client).parameters["timeout_s"].default))
        m = re.search(r"at most (\d+) MiB", README)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual(int(m.group(1)) * 1024 * 1024, MAX_BODY_BYTES)

    def test_how_retry_after_is_used(self) -> None:
        # The floors the README names are the ones the client applies (test_retry checks the waits)
        self.assertIn("a 429 waits the larger of it and the back-off step", README)
        self.assertIn("a 5xx the larger of it and `base_wait_s`", README)
        self.assertIn("`Retry-After: 1` on a first 429 waits 2 s", README)
        self.assertNotIn("honoured as given", README)

    def test_macos_trust_roots_are_explained(self) -> None:
        self.assertIn("`Install Certificates.command`", README)
        self.assertIn("set `SSL_CERT_FILE` to a CA bundle", README)
        self.assertIn("CERTIFICATE_VERIFY_FAILED", README)

    def test_the_supported_key_sources_and_the_enforced_rule(self) -> None:
        self.assertIn(
            "The supported ways to get a key are `KeySource.from_file`, `KeySource.from_env` and the default of `Client()`",
            README,
        )
        self.assertIn("`Client` takes a `Secret`, never a plain `str`", README)
        self.assertNotIn("and nowhere else", README)

    def test_page_count_and_python_floor(self) -> None:
        self.assertIn("one to five pages", README)
        self.assertIn("Python 3.11 or later", README)


if __name__ == "__main__":
    unittest.main()
