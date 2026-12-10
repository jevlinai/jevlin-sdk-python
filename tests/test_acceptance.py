"""Opt-in acceptance check, never in CI: GET /healthz with no key against the live API and one more base URL.

Runs only when JEVLIN_ACCEPTANCE=1; otherwise every test here is skipped. The second base URL comes from
JEVLIN_ACCEPTANCE_BASE_URL, and its test is skipped when that is unset. It lifts the offline tripwire in its
own setUp and restores it in tearDown.
"""
import json
import os
import unittest

from jevlin import UrllibTransport
from tests import install_tripwire, lift_tripwire

ENABLED = os.environ.get("JEVLIN_ACCEPTANCE") == "1"
SKIP = "set JEVLIN_ACCEPTANCE=1 to call the public /healthz routes (manual step before a release)"


@unittest.skipUnless(ENABLED, SKIP)
class AcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        lift_tripwire()

    def tearDown(self) -> None:
        install_tripwire()

    def healthz(self, base: str) -> None:
        resp = UrllibTransport().request("GET", base + "/healthz", headers={}, body=None, timeout_s=30.0)
        if resp.status == 503:
            self.fail("service not ready, retry later")
        ctype = resp.headers.get("content-type", "")
        self.assertEqual(resp.status, 200, f"status {resp.status}, content type {ctype!r}")
        try:
            parsed = json.loads(resp.body.decode("utf-8"))
        except ValueError:
            self.fail(f"status {resp.status}, content type {ctype!r}, body is not JSON")
        self.assertIsInstance(parsed, dict)
        self.assertIs(parsed.get("ok"), True)

    def test_configured_base_url(self) -> None:
        base = os.environ.get("JEVLIN_ACCEPTANCE_BASE_URL")
        if not base:
            self.skipTest("set JEVLIN_ACCEPTANCE_BASE_URL to also check another service")
        self.healthz(base)

    def test_live(self) -> None:
        self.healthz("https://api.jevlin.ai")


if __name__ == "__main__":
    unittest.main()
