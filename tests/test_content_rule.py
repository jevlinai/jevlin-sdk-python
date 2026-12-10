"""No real result or page text. Every URL under tests/ and src/ is on an allowed host."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
ALLOWED_HOSTS = frozenset(
    {
        "example.com",
        "example.org",
        "api.jevlin.ai",
        "jevlin.ai",
        "docs.jevlin.ai",
        "platform.jevlin.ai",
        "www.apache.org",
        "json-schema.org",
        "github.com",
        "127.0.0.1",
        "localhost",
    }
)
_URL = re.compile(r"https?://([^/\s'\"<>?#)\]\\`]+)", re.IGNORECASE)


def disallowed_hosts(text: str) -> list[str]:
    """Hosts in `text`'s http(s) URLs that are not on the allowed list (userinfo and port removed)."""
    bad: list[str] = []
    for authority in _URL.findall(text):
        host = authority.rsplit("@", 1)[-1]
        host = re.sub(r":[0-9]*$", "", host).lower().rstrip(".")
        if host not in ALLOWED_HOSTS:
            bad.append(host)
    return bad


def files() -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for top in ("tests", "src"):
        for p in sorted((ROOT / top).rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
                out.append(p)
    return out


class ContentRuleTests(unittest.TestCase):
    def test_the_scanner_flags_other_hosts(self) -> None:
        fake_news = "https://" + "news.test/x"
        self.assertEqual(disallowed_hosts(f"see {fake_news} and https://example.com/a"), ["news.test"])
        self.assertEqual(disallowed_hosts("http://" + "127.0.0.1.example.com:80/x"), ["127.0.0.1.example.com"])
        self.assertEqual(disallowed_hosts("https" + "://user:pw" + "@example.org:8443/x"), [])
        self.assertEqual(disallowed_hosts("http://127.0.0.1:1234 http://localhost:9"), [])
        self.assertEqual(disallowed_hosts("https" + "://" + "evil.test" + "@example.com/"), [])

    def test_the_scheme_matches_in_any_letter_case(self) -> None:
        for scheme in ("HTTPS://", "Http://", "hTtPs://"):
            with self.subTest(scheme=scheme):
                self.assertEqual(disallowed_hosts(scheme + "News.Test/x " + scheme + "EXAMPLE.COM/a"), ["news.test"])

    def test_the_scan_covers_the_tree(self) -> None:
        names = {p.name for p in files()}
        for name in ("client.py", "fakes.py", "test_content_rule.py", "ci.yml" if False else "py.typed"):
            self.assertIn(name, names)

    def test_every_url_in_tests_and_src_is_on_an_allowed_host(self) -> None:
        for path in files():
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = path.read_text(encoding="utf-8", errors="replace")
                self.assertEqual(disallowed_hosts(text), [])


if __name__ == "__main__":
    unittest.main()
