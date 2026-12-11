# SPDX-License-Identifier: Apache-2.0
"""Whole episodes with a scripted model, driven here without an agent framework: the prompt, the tool calls
through a fake Jevlin API, and the reward of the final reply."""
import json
import unittest

from jevlin_dated_search import Settings, render_prompt, reward
from jevlin_dated_search.tasks import load_tasks
from tests.fake_jevlin import PAGE_A, echo_cutoff, entry, fake_client


def play(item, settings, script, client):
    """Run one episode: `script` is the model's turns, each a tool call `(name, arguments)` or a final reply (a
    str). Returns (the transcript, the reward)."""
    tools = settings.tools(item, client)
    transcript = [{"role": "user", "content": render_prompt(item)}]
    for turn in script:
        if isinstance(turn, str):
            transcript.append({"role": "assistant", "content": turn})
            return transcript, reward(item, turn)
        name, arguments = turn
        transcript.append({"role": "assistant", "tool_call": {"name": name, "arguments": arguments}})
        observation = tools.call(name, arguments) if tools is not None else json.dumps({"error": "no tools"})
        transcript.append({"role": "tool", "content": observation})
    raise AssertionError("the script ended without a final reply")


class EpisodeTests(unittest.TestCase):
    def test_a_search_a_read_and_a_correct_answer_score_one_for_every_item(self):
        for item in load_tasks():
            with self.subTest(id=item["id"]):
                client, transport = fake_client(echo_cutoff(entry(PAGE_A, published=item["as_of"] + "T00:00:00Z")))
                script = [
                    ("search", {"query": "example query"}),
                    ("read", json.dumps({"url": PAGE_A})),
                    f"Reasoning about the pages.\nANSWER: {item['gold']}",
                ]
                transcript, score = play(item, Settings(), script, client)
                self.assertEqual(score, 1.0)
                self.assertEqual([c.json()["as_of"] for c in transport.calls], [item["as_of"] + "T00:00:00Z"] * 2)
                self.assertEqual(json.loads(transcript[2]["content"])["status"], "ok")
                self.assertEqual(json.loads(transcript[4]["content"])["status"], "ok")

    def test_a_wrong_or_missing_answer_scores_zero(self):
        item = next(i for i in load_tasks() if i["answer_type"] == "yes_no")
        wrong = "no" if item["gold"] == "yes" else "yes"
        client, _ = fake_client(echo_cutoff(entry()))
        _, score = play(item, Settings(), [("search", {"query": "q"}), f"ANSWER: {wrong}"], client)
        self.assertEqual(score, 0.0)
        _, score = play(item, Settings(), [f"I think the answer is {item['gold']}."], client)
        self.assertEqual(score, 0.0)

    def test_the_no_search_baseline_answers_from_the_same_prompt_with_no_call_sent(self):
        item = load_tasks()[0]
        client, transport = fake_client(echo_cutoff(entry()))
        transcript, score = play(item, Settings(search=False), [f"ANSWER: {item['gold']}"], client)
        self.assertEqual(score, 1.0)
        self.assertEqual(transcript[0]["content"], render_prompt(item))
        self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
