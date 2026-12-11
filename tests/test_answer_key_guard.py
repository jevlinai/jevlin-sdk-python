"""AnswerKeyGuard: the default rules, a table of URLs matched and not, failing closed, the rules' checks,
and the guard through the tools (a search drops and counts, a read is refused unsent). Every URL on a non-example
host is joined at runtime (see tests.tool_fixtures.url)."""
import json
import unittest

from jevlin.tools import DEFAULT_ANSWER_KEY_RULES, AnswerKeyGuard, ToolSet
from tests.fakes import CUTOFF, FakeTransport
from tests.tool_fixtures import NOON, entry, fetch_reply, page, search_reply, sync_client, url

A = "https://example.com/a"
B = "https://example.org/b"

MATCHED: list[tuple[str, str]] = [
    ("a dataset", url("huggingface.co", "/datasets/example/bench")),
    ("hf.co", url("hf.co", "/datasets/example/bench")),
    ("github", url("github.com", "/example/bench")),
    ("gist", url("gist.github.com", "/example/1")),
    ("raw", url("raw.githubusercontent.com", "/example/bench/main/test.jsonl")),
    ("gist raw", url("gist.githubusercontent.com", "/example/1/raw")),
    ("kaggle", url("kaggle.com", "/datasets/example/bench")),
    ("paperswithcode", url("paperswithcode.com", "/dataset/example")),
    ("http", "http://" + "github.com/example"),
    ("a subdomain", url("www.kaggle.com", "/c/example")),
    ("a deep subdomain", url("a.b.huggingface.co", "/datasets/x")),
    ("a trailing dot", url("github.com.", "/example")),
    ("uppercase", "HTTPS://" + "GitHub.COM/example"),
    ("an uppercase path", url("huggingface.co", "/DATASETS/example")),
    ("userinfo", url("user:pw" + "@" + "github.com", "/example")),
    ("a port", url("github.com:8443", "/example")),
    ("userinfo and a port", url("user" + "@" + "huggingface.co:443", "/datasets/x")),
    ("a fullwidth host", url("ｇｉｔｈｕｂ.com", "/example")),
    ("an ideographic full stop", url("github。com", "/example")),
    ("a percent-escaped path", url("huggingface.co", "/%64atasets/example")),
    ("a doubled slash", url("huggingface.co", "//datasets/example")),
    ("a dot segment", url("huggingface.co", "/models/../datasets/example")),
    ("a query and fragment", url("hf.co", "/datasets/x?split=test#row")),
    ("the dataset API", url("huggingface.co", "/api/datasets/example/bench/parquet/default/test/0.parquet")),
    ("the dataset server", url("datasets-server.huggingface.co", "/rows?dataset=example/bench&split=test")),
    ("large files on GitHub", url("media.githubusercontent.com", "/media/example/bench/main/test.jsonl")),
    # an answer source wrapped in another URL's path or query
    ("an archived copy", url("web.archive.org", "/web/2026/" + "https://" + "github.com/example/bench")),
    ("an archived copy with one slash", url("web.archive.org", "/web/2026/https:/github.com/example/bench")),
    ("an archived http copy", url("web.archive.org", "/web/2026id_/" + "http://" + "hf.co/datasets/x")),
    ("an uppercase wrapped scheme", url("web.archive.org", "/web/2026/HTTPS://" + "GitHub.com/x")),
    ("a redirect in a query", "https://example.com/out?to=" + "https://" + "github.com/x"),
    ("a percent-encoded redirect", "https://example.com/out?to=https%3A%2F%2Fgithub.com%2Fexample"),
    # a translation proxy host, checked as the host it serves
    ("a translated GitHub page", url("github-com.translate.goog", "/example/bench")),
    ("a translated subdomain", url("www-github-com.translate.goog", "/example/bench")),
    ("a translated raw file", url("raw-githubusercontent-com.translate.goog", "/example/bench/main/test.jsonl")),
    ("a translated dataset", url("huggingface-co.translate.goog", "/datasets/x?_x_tr_sl=auto")),
    ("a translated host with a hyphen", url("datasets--server-huggingface-co.translate.goog", "/rows?dataset=x")),
    # a URL with no scheme, read as https
    ("a host and path", "github.com/example/bench"),
    ("a host alone", "github.com"),
    ("a scheme-relative URL", "//github.com/example/bench"),
    ("a host, port and path", "github.com:443/example/bench"),
    ("a dataset path with no scheme", "hf.co/datasets/x"),
    ("the second of two wrapped URLs", "https://example.com/?a=" + "https://" + "example.org/b&c=" + "https://" + "kaggle.com/x"),
    # a percent-escaped host, which a WHATWG URL parser decodes to the rule's host
    ("an escaped first letter", url("%67ithub.com", "/example/bench")),
    ("an escaped dot", url("github%2Ecom", "/example/bench")),
    ("an escaped dot and a trailing dot", url("github%2ecom.", "/example/bench")),
    ("an escaped letter on hf.co", url("%68f.co", "/datasets/example/bench")),
    ("an escaped dot on a dataset host", url("huggingface%2Eco", "/datasets/example/bench")),
    ("two escaped dots", url("raw%2Egithubusercontent%2Ecom", "/example/bench/main/test.jsonl")),
]
NOT_MATCHED: list[tuple[str, str]] = [
    ("a model page", url("huggingface.co", "/models/example")),
    ("the model API", url("huggingface.co", "/api/models/example")),
    ("a translated model page", url("huggingface-co.translate.goog", "/models/x")),
    ("a translated allowed host", url("example-com.translate.goog", "/a")),
    ("a doubled hyphen is a hyphen", url("not--github-com.translate.goog", "/x")),
    ("translate.goog itself", url("translate.goog", "/x")),
    ("an allowed host with no scheme", "example.com/a"),
    ("a model path with no scheme", "hf.co/models/x"),
    ("a path with no host", "/datasets/x"),
    ("a relative path", "datasets/x"),
    ("an empty URL", ""),
    ("another scheme with a host", "mailto:someone" + "@" + "github.com"),
    ("an allowed page in a query", "https://example.com/?next=" + "https://" + "example.org/b"),
    ("an empty wrapped URL", "https://example.com/?next=https://"),
    ("an archived model page", url("web.archive.org", "/web/2026/" + "https://" + "huggingface.co/models/x")),
    ("an answer host in a fragment", "https://example.com/#" + "https://" + "github.com/x"),
    ("the datasets index without its slash", url("huggingface.co", "/datasets")),
    ("notgithub.com", url("notgithub.com", "/")),
    ("github.com as a subdomain of another host", url("github.com.example.com", "/")),
    ("github.com in the path", "https://example.com/github.com/x"),
    ("github.com in the query", "https://example.com/?u=github.com"),
    ("userinfo naming github", url("github.com" + "@" + "example.com", "/")),
    ("example.com", A),
    ("a trailing dot on another host", url("example.com.", "/a")),
    ("an escaped letter on another host", url("%65xample.com", "/a")),
    ("a host of 253 characters", url(("a" * 60 + ".") * 3 + "b" * 58 + ".example.com", "/")),
    ("253 characters and one trailing dot", url(("a" * 60 + ".") * 3 + "b" * 58 + ".example.com.", "/")),
    ("another scheme", "ftp://" + "github.com/x"),
]
UNPARSEABLE: list[tuple[str, object]] = [
    ("not a string", 5),
    ("None", None),
    ("an unclosed IPv6 literal", "http://" + "[::1/x"),
    ("no host", "https:///x"),
    ("an empty label", url("a..b", "/")),
    ("two trailing dots", url("github.com..", "/x")),
    ("a punycode label that does not round-trip", url("xn--github-.com", "/")),
    ("a backslash", "https://example.com\\@github.com/"),
    ("a host over 253 characters", url(("a" * 60 + ".") * 3 + "b" * 59 + ".example.com", "/")),
    ("a host still escaped after one decoding", url("%2567ithub.com", "/x")),
    ("an escape that is not UTF-8", url("%ff.example.com", "/x")),
    ("more than 8 wrapped URLs", "https://example.com/" + "https:/example.org/" * 9),
    ("a wrapped URL with a backslash", "https://example.com/?to=" + "https://" + "example.org%5C" + "@" + "github.com/"),
    ("a wrapped host the IDNA codec refuses", "https://example.com/?to=" + "https://" + "xn--github-.com/"),
]


class GuardTableTests(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = AnswerKeyGuard()

    def test_the_default_rules(self) -> None:
        self.assertEqual(
            DEFAULT_ANSWER_KEY_RULES,
            (
                ("huggingface.co", "/datasets/"),
                ("huggingface.co", "/api/datasets/"),
                ("datasets-server.huggingface.co", ""),
                ("hf.co", "/datasets/"),
                ("github.com", ""),
                ("gist.github.com", ""),
                ("raw.githubusercontent.com", ""),
                ("gist.githubusercontent.com", ""),
                ("media.githubusercontent.com", ""),
                ("kaggle.com", ""),
                ("paperswithcode.com", ""),
            ),
        )
        self.assertEqual(self.guard.rules, DEFAULT_ANSWER_KEY_RULES)

    def test_matched(self) -> None:
        for name, u in MATCHED:
            with self.subTest(name):
                self.assertTrue(self.guard.excludes(u), u)

    def test_not_matched(self) -> None:
        for name, u in NOT_MATCHED:
            with self.subTest(name):
                self.assertFalse(self.guard.excludes(u), u)

    def test_an_unparseable_url_is_excluded(self) -> None:
        for name, u in UNPARSEABLE:
            with self.subTest(name):
                self.assertTrue(self.guard.excludes(u))
        # even with no rules at all: failing closed is not a rule
        empty = AnswerKeyGuard(rules=())
        for name, u in UNPARSEABLE:
            with self.subTest(name, rules="none"):
                self.assertTrue(empty.excludes(u))
        self.assertFalse(empty.excludes(url("github.com", "/x")))

    def test_a_punycode_host_matches_its_unicode_rule_and_back(self) -> None:
        unicode_rule = AnswerKeyGuard(rules=(), extra=[("bücher.example", "")])
        ace_rule = AnswerKeyGuard(rules=(), extra=[("xn--bcher-kva.example", "")])
        for guard in (unicode_rule, ace_rule):
            with self.subTest(rules=guard.rules):
                self.assertTrue(guard.excludes(url("xn--bcher-kva.example", "/x")))
                self.assertTrue(guard.excludes(url("BÜCHER.example", "/x")))
                self.assertTrue(guard.excludes(url("www.xn--bcher-kva.example", "/x")))
                self.assertFalse(guard.excludes(url("bucher.example", "/x")))
                self.assertFalse(guard.excludes(A))


class RuleTests(unittest.TestCase):
    def test_extra_adds_and_rules_replaces(self) -> None:
        guard = AnswerKeyGuard(extra=[("example.org", "/answers/")])
        self.assertEqual(guard.rules, DEFAULT_ANSWER_KEY_RULES + (("example.org", "/answers/"),))
        self.assertTrue(guard.excludes("https://example.org/answers/1"))
        self.assertFalse(guard.excludes("https://example.org/questions/1"))
        narrow = AnswerKeyGuard(rules=[("huggingface.co", "/datasets/"), ("hf.co", "/datasets/")])
        self.assertTrue(narrow.excludes(url("huggingface.co", "/datasets/x")))
        self.assertFalse(narrow.excludes(url("github.com", "/x")))

    def test_a_bad_rule_is_refused(self) -> None:
        bad_rules: list[tuple[str, object]] = [
            ("a host with a path", [("github.com/x", "")]),
            ("a host with a port", [("github.com:443", "")]),
            ("an empty host", [("", "")]),
            ("a trailing dot", [("github.com.", "")]),
            ("a space", [("git hub.com", "")]),
            ("an underscore", [("git_hub.com", "")]),
            ("a label over 63", [("a" * 64 + ".example", "")]),
            ("a host over 253 characters", [(("a" * 60 + ".") * 4 + "example.com", "")]),
            ("a punycode label that does not round-trip", [("xn--github-.com", "")]),
            ("a prefix without a slash", [("github.com", "datasets/")]),
            ("a prefix that is not a string", [("github.com", None)]),
            ("a host that is not a string", [(5, "")]),
            ("not a pair", [("github.com",)]),
            ("a triple", [("github.com", "", "")]),
            ("a string", "github.com"),
            ("a mapping", {"github.com": ""}),
            ("a mapping whose keys are rules", {("example.org", "/x/"): ""}),
            ("not iterable", 5),
        ]
        for name, rules in bad_rules:
            with self.subTest(name, where="extra"):
                with self.assertRaises(ValueError):
                    AnswerKeyGuard(extra=rules)  # type: ignore[arg-type]
            with self.subTest(name, where="rules"):
                with self.assertRaises(ValueError):
                    AnswerKeyGuard(rules=rules)  # type: ignore[arg-type]

    def test_a_rule_prefix_is_normalized_as_a_url_path_is(self) -> None:
        rows = [
            (("example.org", "/Answers/"), "https://example.org/Answers/key-1"),
            (("example.org", "/answers%2Fkeys/"), "https://example.org/answers/keys/1"),
            (("example.org", "//answers/"), "https://example.org/answers/1"),
            (("example.org", "/answers/./keys/"), "https://example.org/answers/keys/1"),
        ]
        for rule, target in rows:
            with self.subTest(rule=rule):
                self.assertTrue(AnswerKeyGuard(rules=[], extra=[rule]).excludes(target))
                self.assertTrue(AnswerKeyGuard(rules=[rule]).excludes(target))
                self.assertFalse(AnswerKeyGuard(rules=[rule]).excludes("https://example.org/questions/1"))

    def test_a_list_pair_and_an_uppercase_host_are_rules(self) -> None:
        guard = AnswerKeyGuard(rules=[["Example.org", "/x/"]])  # type: ignore[list-item]
        self.assertTrue(guard.excludes("https://example.org/x/1"))

    def test_repr_and_rules_are_read_only(self) -> None:
        guard = AnswerKeyGuard()
        self.assertEqual(repr(guard), "AnswerKeyGuard(11 rules)")
        with self.assertRaises(AttributeError):
            guard.rules = ()  # type: ignore[misc]


class GuardThroughToolsTests(unittest.TestCase):
    def test_a_search_drops_and_counts_excluded_results(self) -> None:
        transport = FakeTransport(
            search_reply(
                NOON,
                entry(A),
                entry(url("github.com", "/example/bench")),
                entry(B, canonical=url("huggingface.co", "/datasets/example/bench")),
                entry(url("huggingface.co", "/models/example")),
                entry(url("www.kaggle.com", "/c/example"), "2026-03-01T13:00:00Z"),
            )
        )
        ts = ToolSet(sync_client(transport), as_of=NOON, guard=AnswerKeyGuard())
        obs = ts.search("q")
        results = obs["results"]
        assert isinstance(results, list)
        self.assertEqual(
            [(r["ref"], r["url"]) for r in results],
            [("s1.r1", A), ("s1.r2", url("huggingface.co", "/models/example"))],
        )
        stats = ts.stats()
        # a page both late and excluded counts once, as late
        self.assertEqual((stats.dropped_answer_key, stats.dropped_after_cutoff_instant), (2, 1))

    def test_a_search_with_only_excluded_results_has_none(self) -> None:
        transport = FakeTransport(search_reply(CUTOFF, entry(url("github.com", "/x"))))
        ts = ToolSet(sync_client(transport), as_of=CUTOFF, guard=AnswerKeyGuard())
        self.assertEqual(ts.search("q"), {"search_id": "s1", "status": "no_results", "query": "q", "results": []})

    def test_a_search_result_on_an_escaped_host_is_dropped(self) -> None:
        transport = FakeTransport(search_reply(CUTOFF, entry(A), entry(url("%68f.co", "/datasets/example/bench"))))
        ts = ToolSet(sync_client(transport), as_of=CUTOFF, guard=AnswerKeyGuard())
        results = ts.search("q")["results"]
        assert isinstance(results, list)
        self.assertEqual([r["url"] for r in results], [A])
        self.assertEqual(ts.stats().dropped_answer_key, 1)

    def test_a_result_url_is_checked_when_its_canonical_url_differs(self) -> None:
        transport = FakeTransport(search_reply(CUTOFF, entry(url("github.com", "/example/bench"), canonical=A)))
        ts = ToolSet(sync_client(transport), as_of=CUTOFF, guard=AnswerKeyGuard())
        self.assertEqual(ts.search("q")["results"], [])
        self.assertEqual(ts.stats().dropped_answer_key, 1)

    def test_the_read_budget_comes_before_the_guard(self) -> None:
        transport = FakeTransport(fetch_reply(CUTOFF, page()))
        ts = ToolSet(sync_client(transport), as_of=CUTOFF, guard=AnswerKeyGuard(), max_reads=1)
        self.assertEqual(ts.read(A)["status"], "ok")
        self.assertEqual(ts.read(url("github.com", "/x")), {"status": "error", "error": "budget exhausted"})
        self.assertEqual(ts.stats().refused_answer_key, 0)

    def test_a_search_result_with_no_scheme_is_checked(self) -> None:
        transport = FakeTransport(search_reply(CUTOFF, entry(A), entry("github.com/example/bench"), entry("example.org/b")))
        ts = ToolSet(sync_client(transport), as_of=CUTOFF, guard=AnswerKeyGuard())
        results = ts.search("q")["results"]
        assert isinstance(results, list)
        self.assertEqual([r["url"] for r in results], [A, "example.org/b"])
        self.assertEqual(ts.stats().dropped_answer_key, 1)

    def test_a_wrapped_answer_source_is_dropped_and_refused(self) -> None:
        archived = url("web.archive.org", "/web/2026/" + "https://" + "github.com/example/bench")
        transport = FakeTransport(search_reply(CUTOFF, entry(A), entry(archived)), fetch_reply(CUTOFF, page()))
        ts = ToolSet(sync_client(transport), as_of=CUTOFF, guard=AnswerKeyGuard())
        results = ts.search("q")["results"]
        assert isinstance(results, list)
        self.assertEqual([r["url"] for r in results], [A])
        self.assertEqual(ts.read(archived)["error"], "source excluded")
        self.assertEqual(len(transport.calls), 1)  # the search only
        stats = ts.stats()
        self.assertEqual((stats.dropped_answer_key, stats.refused_answer_key), (1, 1))

    def test_a_read_of_an_escaped_host_is_invalid_and_unsent(self) -> None:
        for guard in (AnswerKeyGuard(), None):
            with self.subTest(guard=guard):
                transport = FakeTransport(fetch_reply(CUTOFF, page()))
                ts = ToolSet(sync_client(transport), as_of=CUTOFF, guard=guard)
                for target in (url("%67ithub.com", "/example/bench"), url("%65xample.com", "/a")):
                    self.assertEqual(
                        ts.read(target), {"status": "error", "error": "invalid arguments: give url as one http(s) URL"}
                    )
                self.assertEqual(transport.calls, [])
                self.assertEqual(ts.stats().reads, 0)

    def test_a_read_that_returns_an_answer_source_is_withheld(self) -> None:
        short = "https://example.com/r/abc"  # a shortener or redirect on an allowed host
        target = url("github.com", "/example/bench/blob/main/answers.jsonl")
        for returned in (target, 5):
            with self.subTest(returned=returned):
                fetched = {**page(content="Example answer rows.", page_url=short), "url": returned}
                transport = FakeTransport(fetch_reply(CUTOFF, fetched))
                ts = ToolSet(sync_client(transport), as_of=CUTOFF, guard=AnswerKeyGuard())
                self.assertEqual(
                    ts.read(short),
                    {"read_id": None, "ref": None, "status": "error", "url": short, "title": None, "text": "", "error": "source excluded"},
                )
                self.assertEqual(len(transport.calls), 1)
                stats = ts.stats()
                self.assertEqual((stats.reads, stats.dropped_answer_key, stats.refused_answer_key), (1, 1, 0))

    def test_a_read_that_returns_an_allowed_page_or_no_url_is_shown(self) -> None:
        for returned in ("https://example.org/b", None):
            with self.subTest(returned=returned):
                fetched = page(content="Example text.")
                if returned is None:
                    del fetched["url"]
                else:
                    fetched["url"] = returned
                ts = ToolSet(sync_client(FakeTransport(fetch_reply(CUTOFF, fetched))), as_of=CUTOFF, guard=AnswerKeyGuard())
                self.assertEqual(ts.read(A)["text"], "Example text.")
                self.assertEqual(ts.stats().dropped_answer_key, 0)

    def test_without_a_guard_the_returned_url_is_not_checked(self) -> None:
        fetched = page(content="Example text.", page_url=url("github.com", "/example/bench"))
        ts = ToolSet(sync_client(FakeTransport(fetch_reply(CUTOFF, fetched))), as_of=CUTOFF)
        self.assertEqual(ts.read(A)["status"], "ok")

    def test_a_read_of_an_excluded_url_is_refused_unsent(self) -> None:
        transport = FakeTransport(fetch_reply(CUTOFF, page()))
        ts = ToolSet(sync_client(transport), as_of=CUTOFF, guard=AnswerKeyGuard(), max_reads=1)
        target = url("raw.githubusercontent.com", "/example/bench/main/answers.jsonl")
        self.assertEqual(
            json.loads(ts.call("read", {"url": target})),
            {"read_id": None, "ref": None, "status": "error", "url": target, "title": None, "text": "", "error": "source excluded"},
        )
        self.assertEqual(transport.calls, [])
        stats = ts.stats()
        self.assertEqual((stats.reads, stats.refused_answer_key), (0, 1))
        # not counted against max_reads: the one read allowed still goes out, as p1
        self.assertEqual(ts.read(A)["read_id"], "p1")
        self.assertEqual(len(transport.calls), 1)

    def test_the_guard_is_opt_in(self) -> None:
        transport = FakeTransport(
            search_reply(CUTOFF, entry(url("github.com", "/x"))), fetch_reply(CUTOFF, page(page_url=url("github.com", "/x")))
        )
        ts = ToolSet(sync_client(transport), as_of=CUTOFF)
        results = ts.search("q")["results"]
        assert isinstance(results, list)
        self.assertEqual(len(results), 1)
        self.assertEqual(ts.read(url("github.com", "/x"))["status"], "ok")
        self.assertEqual(ts.stats().dropped_answer_key + ts.stats().refused_answer_key, 0)


if __name__ == "__main__":
    unittest.main()
