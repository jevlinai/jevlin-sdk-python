# SPDX-License-Identifier: Apache-2.0
"""Each episode's tools, through a fake Jevlin API: the no-search baseline has none, every call carries the item's
own cutoff, later results are dropped, the answer-key guard is on by default, and the key never shows."""
import dataclasses
import datetime as dt
import json
import logging
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from jevlin import ConfigError, SnapshotGuardError
from jevlin.tools import ToolSet

from jevlin_dated_search import DEFAULT_MAX_READS, DEFAULT_MAX_SEARCHES, Settings, render_prompt
from jevlin_dated_search.tasks import load_tasks
from tests.fake_jevlin import (
    PAGE_A,
    PAGE_B,
    SENTINEL,
    FakeJevlin,
    echo_cutoff,
    entry,
    fake_client,
    fetch_reply,
    https,
    page,
)


def day_shift(as_of: str, days: int) -> str:
    return (dt.date.fromisoformat(as_of) + dt.timedelta(days=days)).isoformat()


class BaselineTests(unittest.TestCase):
    def test_the_no_search_baseline_has_no_tools_and_sends_nothing(self):
        client, transport = fake_client(echo_cutoff(entry()))
        for item in load_tasks():
            with self.subTest(id=item["id"]):
                self.assertIsNone(Settings(search=False).tools(item, client))
        self.assertEqual(transport.calls, [])

    def test_search_on_gives_a_dated_tool_set(self):
        client, _ = fake_client(echo_cutoff(entry()))
        item = load_tasks()[0]
        self.assertIsInstance(Settings().tools(item, client), ToolSet)
        self.assertIsInstance(Settings(search=True).tools(item, client), ToolSet)


class CutoffTests(unittest.TestCase):
    def test_every_search_and_read_sends_its_own_items_cutoff(self):
        for item in load_tasks():
            with self.subTest(id=item["id"]):
                client, transport = fake_client(echo_cutoff(entry()))
                tools = Settings().tools(item, client)
                tools.search("example query")
                tools.read(PAGE_A)
                want = item["as_of"] + "T00:00:00Z"
                self.assertEqual([c.json()["as_of"] for c in transport.calls], [want, want])

    def test_items_with_different_dates_send_different_cutoffs(self):
        sent = set()
        for item in load_tasks():
            client, transport = fake_client(echo_cutoff(entry()))
            Settings().tools(item, client).search("example query")
            sent.add(transport.calls[0].json()["as_of"])
        self.assertEqual(sent, {item["as_of"] + "T00:00:00Z" for item in load_tasks()})
        self.assertGreater(len(sent), 1)

    def test_a_result_dated_after_the_cutoff_is_dropped(self):
        # the cutoff is midnight UTC at the start of as_of: a page from later that day, timed or dated by the day
        # alone, is after it
        for item in load_tasks():
            with self.subTest(id=item["id"]):
                as_of = item["as_of"]
                before = entry(PAGE_A, published=day_shift(as_of, -1) + "T23:59:59Z")
                timed_after = entry(https("example.com", "/later"), published=as_of + "T00:00:01Z")
                same_day = entry(PAGE_B, published=as_of)
                client, _ = fake_client(echo_cutoff(before, timed_after, same_day))
                tools = Settings().tools(item, client)
                obs = tools.search("example query")
                self.assertEqual([r["url"] for r in obs["results"]], [PAGE_A])
                self.assertEqual(tools.stats().dropped_after_cutoff_instant, 2)

    def test_a_result_from_a_later_day_stops_the_episode_and_never_reaches_the_model(self):
        # the service drops such results itself; one that still arrives is a possible leak, raised to the operator
        item = load_tasks()[0]
        later = entry(PAGE_B, published=day_shift(item["as_of"], 1), title="Example later title")
        client, _ = fake_client(echo_cutoff(entry(PAGE_A), later))
        tools = Settings().tools(item, client)
        with self.assertRaises(SnapshotGuardError):
            tools.search("example query")

    def test_a_page_published_after_the_cutoff_is_withheld_from_a_read(self):
        item = load_tasks()[0]
        late = page(PAGE_A, content="Example late text.", published=item["as_of"] + "T08:00:00Z")
        client, _ = fake_client(lambda call: fetch_reply(call.json()["as_of"], late))
        tools = Settings().tools(item, client)
        obs = tools.read(PAGE_A)
        self.assertEqual(obs["status"], "no_content")
        self.assertNotIn("Example late text.", json.dumps(obs))
        self.assertEqual(tools.stats().dropped_after_cutoff_instant, 1)

    def test_no_tool_definition_lets_the_model_set_a_date(self):
        client, _ = fake_client(echo_cutoff(entry()))
        tools = Settings().tools(load_tasks()[0], client)
        for definition in tools.definitions("openai"):
            properties = definition["function"]["parameters"]["properties"]
            self.assertEqual(len(properties), 1)
            self.assertTrue(set(properties) <= {"query", "url"})

    def test_a_date_argument_from_the_model_is_refused_unsent(self):
        client, transport = fake_client(echo_cutoff(entry()))
        tools = Settings().tools(load_tasks()[0], client)
        out = json.loads(tools.call("search", {"query": "q", "as_of": "2027-01-01T00:00:00Z"}))
        self.assertEqual(out["status"], "error")
        self.assertEqual(transport.calls, [])


class BudgetTests(unittest.TestCase):
    def test_the_defaults_are_four_searches_and_two_reads(self):
        self.assertEqual((DEFAULT_MAX_SEARCHES, DEFAULT_MAX_READS), (4, 2))
        client, transport = fake_client(echo_cutoff(entry()))
        tools = Settings().tools(load_tasks()[0], client)
        searches = [tools.search(f"query {n}") for n in range(5)]
        reads = [tools.read(f"https://example.com/{n}") for n in range(3)]
        self.assertEqual([o["status"] for o in searches[:4]], ["ok"] * 4)
        self.assertEqual(searches[4], {"status": "error", "error": "budget exhausted"})
        self.assertEqual([o["status"] for o in reads[:2]], ["ok"] * 2)
        self.assertEqual(reads[2], {"status": "error", "error": "budget exhausted"})
        self.assertEqual(len(transport.calls), 6)

    def test_the_budgets_are_settings(self):
        client, transport = fake_client(echo_cutoff(entry()))
        tools = Settings(max_searches=1, max_reads=0).tools(load_tasks()[0], client)
        tools.search("a")
        tools.search("b")
        tools.read(PAGE_A)
        self.assertEqual(len(transport.calls), 1)


class GuardTests(unittest.TestCase):
    GUARDED = (
        https("github.com", "/example/answers"),
        https("huggingface.co", "/datasets/example/answers"),
        https("www.kaggle.com", "/example"),
    )

    def test_the_guard_is_on_by_default_and_a_guarded_result_never_reaches_an_observation(self):
        client, _ = fake_client(echo_cutoff(entry(PAGE_A), *(entry(u) for u in self.GUARDED)))
        tools = Settings().tools(load_tasks()[0], client)
        obs = tools.search("example query")
        text = json.dumps(obs)
        self.assertEqual([r["url"] for r in obs["results"]], [PAGE_A])
        for guarded in self.GUARDED:
            self.assertNotIn(guarded, text)
        self.assertEqual(tools.stats().dropped_answer_key, len(self.GUARDED))

    def test_a_read_of_a_guarded_url_is_refused_unsent(self):
        client, transport = fake_client(echo_cutoff(entry()))
        tools = Settings().tools(load_tasks()[0], client)
        for guarded in self.GUARDED:
            obs = tools.read(guarded)
            self.assertEqual((obs["status"], obs["error"], obs["text"]), ("error", "source excluded", ""))
        self.assertEqual(transport.calls, [])

    def test_a_read_that_lands_on_a_guarded_page_shows_none_of_it(self):
        landed = page(self.GUARDED[0], content="Example guarded text.")
        client, _ = fake_client(lambda call: fetch_reply(call.json()["as_of"], landed))
        obs = Settings().tools(load_tasks()[0], client).read(PAGE_A)
        text = json.dumps(obs)
        self.assertEqual(obs["error"], "source excluded")
        self.assertNotIn("Example guarded text.", text)
        self.assertNotIn(self.GUARDED[0], text)

    def test_the_guard_can_be_turned_off(self):
        client, _ = fake_client(echo_cutoff(entry(PAGE_A), entry(self.GUARDED[0])))
        obs = Settings(answer_key_guard=False).tools(load_tasks()[0], client).search("example query")
        self.assertEqual([r["url"] for r in obs["results"]], [PAGE_A, self.GUARDED[0]])


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(self.format(record))


class KeyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.key_file = pathlib.Path(tmp.name) / "jevlin.key"
        self.key_file.write_text(SENTINEL + "\n", encoding="utf-8")
        os.chmod(self.key_file, 0o600)
        self.capture = LogCapture()
        root = logging.getLogger()
        self.old_level = root.level
        root.addHandler(self.capture)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, self.capture)
        self.addCleanup(root.setLevel, self.old_level)

    def run_episode(self, settings, respond):
        transport = FakeJevlin(respond)
        item = load_tasks()[0]
        tools = settings.tools(item, settings.client(transport=transport))
        observations = [tools.search("example query"), tools.read(PAGE_A), tools.search("another query")]
        return item, tools, transport, observations

    def assert_nowhere(self, *texts):
        for text in texts:
            self.assertNotIn(SENTINEL, text)
            self.assertNotIn(SENTINEL[3:], text)

    def test_a_key_from_a_file_reaches_only_the_authorization_header(self):
        settings = Settings(key_file=str(self.key_file))
        # a server that echoes the key in a result's title and in a page's text: no observation may carry it
        respond = echo_cutoff(
            entry(PAGE_A, title="Example " + SENTINEL), pages=(page(PAGE_A, content="Example " + SENTINEL),)
        )
        item, tools, transport, observations = self.run_episode(settings, respond)
        self.assertEqual(transport.calls[0].headers.get("Authorization"), "Bearer " + SENTINEL)  # the key was used
        self.assert_nowhere(
            repr(settings),
            json.dumps(dataclasses.asdict(settings)),
            render_prompt(item),
            repr(tools),
            repr(tools.stats()),
            *(json.dumps(o) for o in observations),
            "\n".join(self.capture.lines),
        )

    def test_without_a_key_file_the_key_comes_from_the_environment(self):
        with mock.patch.dict(os.environ, {"JEVLIN_API_KEY": SENTINEL}):
            settings = Settings()
            item, tools, transport, observations = self.run_episode(settings, echo_cutoff(entry()))
        self.assertEqual(transport.calls[0].headers.get("Authorization"), "Bearer " + SENTINEL)
        self.assert_nowhere(repr(settings), json.dumps(dataclasses.asdict(settings)), repr(tools),
                            *(json.dumps(o) for o in observations), "\n".join(self.capture.lines))

    def test_a_missing_key_is_a_config_error_that_names_nothing(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ConfigError) as caught:
                Settings().client()
        missing = pathlib.Path(self.key_file.parent) / "absent.key"
        with self.assertRaises(ConfigError) as caught_file:
            Settings(key_file=str(missing)).client()
        self.assertNotIn(str(missing), str(caught_file.exception))
        self.assertNotIn("JEVLIN_API_KEY", str(caught.exception))


class SettingsTests(unittest.TestCase):
    def test_the_defaults(self):
        self.assertEqual(
            dataclasses.asdict(Settings()),
            {"search": True, "max_searches": 4, "max_reads": 2, "answer_key_guard": True, "key_file": None},
        )

    def test_bad_values_are_refused(self):
        for kwargs in (
            {"search": "yes"},
            {"search": 1},
            {"answer_key_guard": None},
            {"max_searches": -1},
            {"max_searches": 101},
            {"max_reads": True},
            {"max_reads": 2.0},
            {"key_file": 7},
        ):
            with self.subTest(**{k: repr(v) for k, v in kwargs.items()}), self.assertRaises(ValueError):
                Settings(**kwargs)


if __name__ == "__main__":
    unittest.main()
