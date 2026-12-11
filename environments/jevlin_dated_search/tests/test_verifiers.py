# SPDX-License-Identifier: Apache-2.0
"""The verifiers environment, offline: verifiers' own loader finds and loads the taskset, the tool server's tools
run over a fake Jevlin API, and the task's reward scores the final reply.

Skipped unless verifiers imports. No rollout runs here: the stock harness installs its chat program with network
access, and these tests have none."""
import asyncio
import datetime as dt
import json
import os
import pathlib
import tempfile
import unittest

from jevlin import HttpResponse
from jevlin.tools import definitions

from jevlin_dated_search import render_prompt
from jevlin_dated_search.tasks import load_tasks
from tests.fake_jevlin import PAGE_A, SENTINEL, FakeJevlin, echo_cutoff, entry, https, search_reply

try:
    import verifiers.v1 as vf
except ImportError:
    vf = None

if vf is not None:
    from mcp.server.mcpserver import MCPServer
    from verifiers.v1.session import hook_boundary
    from verifiers.v1.utils.loaders import default_harness_id, taskset_class

    from jevlin_dated_search import JevlinDatedSearchTaskset
    from jevlin_dated_search.environment import (
        JevlinDatedSearchData,
        JevlinDatedSearchTask,
        JevlinDatedSearchTaskConfig,
    )
    from jevlin_dated_search.toolset import (
        STOPPED,
        JevlinDatedSearchState,
        JevlinDatedSearchToolset,
        JevlinDatedSearchToolsetConfig,
    )

TASKSET_ID = "jevlin-dated-search"


def key_file(test: unittest.TestCase) -> str:
    """The test key in a file only its owner can read, removed after the test."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    path = pathlib.Path(tmp.name) / "jevlin.key"
    path.write_text(SENTINEL + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    return str(path)


def refused(_call) -> HttpResponse:
    """A 401: the service refused the key."""
    return HttpResponse(status=401, body=b'{"error":"unauthorized"}', seconds=0.01, headers={})


def env_config(task: dict) -> dict:
    """The environment's config as the README gives it: the null harness, in a local subprocess."""
    return {
        "taskset": {"id": TASKSET_ID, "task": task},
        "agent": {"harness": {"id": "null"}, "runtime": {"type": "subprocess"}},
    }


def data_of(item: dict) -> "JevlinDatedSearchData":
    return JevlinDatedSearchData(id=item["id"], name=item["id"], prompt=render_prompt(item), item=item)


def trace_with(reply: str, state: "JevlinDatedSearchState | None" = None) -> "vf.Trace":
    """A finished trace whose final reply is `reply`, built without a rollout."""
    trace = vf.Trace.model_construct(root_reply=reply)
    trace.state = state if state is not None else JevlinDatedSearchState()
    return trace


@unittest.skipIf(vf is None, "verifiers is not installed")
class LoaderTests(unittest.TestCase):
    def test_the_taskset_id_finds_this_packages_one_taskset(self):
        self.assertIs(taskset_class(TASKSET_ID), JevlinDatedSearchTaskset)

    def test_the_package_brings_no_harness_so_the_null_harness_is_chosen_in_the_config(self):
        self.assertEqual(default_harness_id(TASKSET_ID), "bash")  # verifiers' default, without a pin
        config = vf.resolve_env_config(env_config({"tools": {"key_file": key_file(self)}}))
        self.assertEqual(config.agent_harnesses()["agent"].id, "null")
        self.assertEqual(config.agent.runtime.type, "subprocess")

    def test_load_environment_yields_every_item_as_a_task_in_file_order(self):
        path = key_file(self)
        env = vf.load_environment(vf.resolve_env_config(env_config({"tools": {"key_file": path}})))
        tasks = list(env.taskset)
        items = load_tasks()
        self.assertEqual(len(tasks), len(items))
        for idx, (task, item) in enumerate(zip(tasks, items, strict=True)):
            with self.subTest(id=item["id"]):
                self.assertIsInstance(task, JevlinDatedSearchTask)
                self.assertEqual(task.data.idx, idx)
                self.assertEqual((task.data.id, task.data.name), (item["id"], item["id"]))
                self.assertEqual(task.data.prompt, render_prompt(item))
                self.assertIsNone(task.data.system_prompt)
                self.assertEqual(task.data.item, item)
                self.assertTrue(task.config.search)
                self.assertEqual(task.config.tools.key_file, path)
        self.assertEqual(len({task.key for task in tasks}), len(tasks))

    def test_search_on_gives_one_tool_server_per_rollout_and_off_gives_none(self):
        path = key_file(self)
        on = JevlinDatedSearchTaskConfig(tools={"key_file": path, "max_searches": 3, "max_reads": 1})
        servers = JevlinDatedSearchTask.toolsets(on)
        self.assertEqual([type(s) for s in servers], [JevlinDatedSearchToolset])
        self.assertEqual((servers[0].config.key_file, servers[0].config.max_searches), (path, 3))
        self.assertEqual(JevlinDatedSearchTask.toolsets(JevlinDatedSearchTaskConfig(search=False)), [])

    def test_the_baseline_has_the_same_prompts_and_needs_no_key(self):
        env = vf.load_environment(vf.resolve_env_config(env_config({"search": False})))
        tasks = list(env.taskset)
        self.assertEqual([t.data.prompt for t in tasks], [render_prompt(item) for item in load_tasks()])
        self.assertEqual(JevlinDatedSearchTask.toolsets(tasks[0].config), [])

    def test_search_without_a_key_file_is_refused_before_any_rollout(self):
        with self.assertRaises(ValueError) as caught:
            JevlinDatedSearchTask.toolsets(JevlinDatedSearchTaskConfig())
        self.assertIn("key_file", str(caught.exception))

    def test_the_config_holds_the_key_files_path_never_the_key(self):
        path = key_file(self)
        config = vf.resolve_env_config(env_config({"tools": {"key_file": path}}))
        dumped = config.model_dump_json()
        self.assertIn(json.dumps(path)[1:-1], dumped)
        self.assertNotIn(SENTINEL, dumped)
        self.assertNotIn(SENTINEL, JevlinDatedSearchToolsetConfig(key_file=path).model_dump_json())


@unittest.skipIf(vf is None, "verifiers is not installed")
class ToolsetTests(unittest.TestCase):
    def server(self, respond, item, **options):
        """A tool server set up for `item` as verifiers does it for a rollout, over a fake Jevlin API."""
        server = JevlinDatedSearchToolset(JevlinDatedSearchToolsetConfig(key_file=key_file(self), **options))
        server.transport = FakeJevlin(respond)
        asyncio.run(server.setup_task(data_of(item)))
        return server, server.transport

    def test_the_model_sees_search_and_read_with_the_tool_layers_descriptions_and_no_date(self):
        mcp = MCPServer("test")
        server = JevlinDatedSearchToolset(JevlinDatedSearchToolsetConfig(key_file=key_file(self)))
        server.register(mcp)
        tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
        self.assertEqual(server.server_name, "")
        self.assertEqual(sorted(tools), ["read", "search"])
        want = {d["name"]: d for d in definitions("mcp")}
        for name, argument in (("search", "query"), ("read", "url")):
            with self.subTest(tool=name):
                self.assertEqual(tools[name].description, want[name]["description"])
                self.assertEqual(list(tools[name].input_schema["properties"]), [argument])
                self.assertEqual(tools[name].input_schema["required"], [argument])

    def test_every_call_carries_its_items_cutoff_with_the_key_from_the_file(self):
        for item in load_tasks():
            with self.subTest(id=item["id"]):
                server, transport = self.server(echo_cutoff(entry(PAGE_A)), item)
                searched = json.loads(asyncio.run(server.search(query="example query")))
                read = json.loads(asyncio.run(server.read(url=PAGE_A)))
                self.assertEqual((searched["status"], read["status"]), ("ok", "ok"))
                want = item["as_of"] + "T00:00:00Z"
                self.assertEqual([c.json()["as_of"] for c in transport.calls], [want, want])
                self.assertEqual(transport.calls[0].headers.get("Authorization"), "Bearer " + SENTINEL)
                self.assertEqual((server.state.searches, server.state.reads), (1, 1))
                self.assertIsNone(server.state.stop_reason)

    def test_the_per_rollout_budget_holds(self):
        item = load_tasks()[0]
        server, transport = self.server(echo_cutoff(entry(PAGE_A)), item, max_searches=1, max_reads=0)
        self.assertEqual(json.loads(asyncio.run(server.search(query="one")))["status"], "ok")
        self.assertEqual(json.loads(asyncio.run(server.search(query="two")))["error"], "budget exhausted")
        self.assertEqual(json.loads(asyncio.run(server.read(url=PAGE_A)))["error"], "budget exhausted")
        self.assertEqual(len(transport.calls), 1)
        self.assertIsNone(server.state.stop_reason)

    def test_the_answer_key_guard_is_on_by_default(self):
        item = load_tasks()[0]
        server, transport = self.server(echo_cutoff(entry(PAGE_A)), item)
        observation = json.loads(asyncio.run(server.read(url=https("huggingface.co", "/datasets/example/answers"))))
        self.assertEqual((observation["status"], observation["error"]), ("error", "source excluded"))
        self.assertEqual(transport.calls, [])

    def test_an_operator_error_stops_the_rollout_and_the_model_sees_none_of_it(self):
        item = load_tasks()[0]
        later = (dt.date.fromisoformat(item["as_of"]) + dt.timedelta(days=1)).isoformat()
        secret_title = "Example title from a later day"
        cases = {
            "AuthError": refused,
            "SnapshotGuardError": lambda call: search_reply(
                call.json()["as_of"], entry(PAGE_A, published=later + "T12:00:00Z", title=secret_title)
            ),
        }
        for want, respond in cases.items():
            with self.subTest(error=want):
                server, transport = self.server(respond, item)
                first = asyncio.run(server.search(query="example query"))
                self.assertEqual(first, STOPPED)
                self.assertEqual(server.state.stop_reason, want)
                sent = len(transport.calls)
                self.assertEqual(asyncio.run(server.read(url=PAGE_A)), STOPPED)  # nothing more is sent
                self.assertEqual(len(transport.calls), sent)
                shown = first + server.state.model_dump_json()
                for text in (SENTINEL, secret_title, PAGE_A, later):
                    self.assertNotIn(text, shown)

    def test_setup_without_a_key_file_fails_before_any_call(self):
        server = JevlinDatedSearchToolset(JevlinDatedSearchToolsetConfig())
        server.transport = FakeJevlin(echo_cutoff(entry()))
        with self.assertRaises(ValueError) as caught:
            asyncio.run(server.setup_task(data_of(load_tasks()[0])))
        self.assertIn("key_file", str(caught.exception))
        self.assertEqual(server.transport.calls, [])

    def test_the_server_runs_as_its_own_module(self):
        # verifiers starts a tool server as `python -m <the class's module>`
        self.assertEqual(JevlinDatedSearchToolset.__module__, "jevlin_dated_search.toolset")
        source = pathlib.Path(__file__).parents[1] / "jevlin_dated_search" / "toolset.py"
        self.assertIn('if __name__ == "__main__":\n    JevlinDatedSearchToolset.run()', source.read_text())


@unittest.skipIf(vf is None, "verifiers is not installed")
class RewardTests(unittest.TestCase):
    def score(self, item, trace):
        task = JevlinDatedSearchTask(data_of(item), JevlinDatedSearchTaskConfig())
        asyncio.run(task.score(trace))
        return trace

    def test_the_gold_answer_on_the_answer_line_scores_one_for_every_item(self):
        for item in load_tasks():
            with self.subTest(id=item["id"]):
                trace = self.score(item, trace_with(f"Reasoning.\nANSWER: {item['gold']}"))
                self.assertEqual(trace.rewards["correct"].score, 1.0)
                self.assertEqual(trace.reward, 1.0)
                self.assertIsNone(trace.dropped)

    def test_a_wrong_or_missing_answer_scores_zero(self):
        item = next(i for i in load_tasks() if i["answer_type"] == "yes_no")
        wrong = "no" if item["gold"] == "yes" else "yes"
        for reply in (f"ANSWER: {wrong}", f"I think the answer is {item['gold']}.", ""):
            with self.subTest(reply=reply):
                self.assertEqual(self.score(item, trace_with(reply)).reward, 0.0)

    def test_the_metrics_count_the_rollouts_calls(self):
        item = load_tasks()[0]
        trace = self.score(item, trace_with(f"ANSWER: {item['gold']}", JevlinDatedSearchState(searches=3, reads=1)))
        self.assertEqual((trace.metrics["searches"], trace.metrics["reads"]), (3.0, 1.0))

    def test_a_rollout_the_tools_stopped_ends_unscored_and_dropped(self):
        item = load_tasks()[0]
        task = JevlinDatedSearchTask(data_of(item), JevlinDatedSearchTaskConfig())
        [stop] = task.hooks("stop")
        self.assertEqual(stop.__name__, "tools_stopped")
        self.assertIs(stop.stop_skip_scoring, True)
        self.assertIs(hook_boundary(stop, allow_trace=True), vf.Trace)  # verifiers hands it the trace
        running = trace_with("")
        self.assertIs(stop(running), False)
        self.assertIsNone(running.dropped)
        stopped = trace_with("", JevlinDatedSearchState(stop_reason="AuthError"))
        self.assertEqual(stop(stopped), (True, {"error": "AuthError"}))
        self.assertIn("AuthError", stopped.dropped)
        # stopped on the last turn, with no model call after it to run the stop: the reward drops it too
        late = self.score(item, trace_with(f"ANSWER: {item['gold']}", JevlinDatedSearchState(stop_reason="AuthError")))
        self.assertEqual(late.reward, 0.0)
        self.assertIn("AuthError", late.dropped)


if __name__ == "__main__":
    unittest.main()
