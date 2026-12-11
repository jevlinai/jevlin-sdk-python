# SPDX-License-Identifier: Apache-2.0
"""What the policy sees (only the question, the choices, the as_of date and the answer format) and how the
answer line is read."""
import unittest

from jevlin_dated_search import prompt
from jevlin_dated_search.prompt import parse_answer, render_prompt, reward
from jevlin_dated_search.tasks import load_tasks

# the fields the policy must never see, each replaced by a marker that must not reach the prompt
HIDDEN = ("gold", "sources", "event_date", "resolution_date", "unknowable_because", "category", "id", "tolerance")


def marked(item):
    """`item` with every hidden field set to a marker naming it."""
    out = dict(item)
    for field in HIDDEN:
        out[field] = f"MARKER-{field}-MARKER"
    return out


class PromptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items = load_tasks()

    def test_each_items_prompt_depends_only_on_what_the_policy_may_see(self):
        for item in self.items:
            with self.subTest(id=item["id"]):
                text = render_prompt(item)
                self.assertEqual(render_prompt(marked(item)), text)
                self.assertNotIn("MARKER", render_prompt(marked(item)))

    def test_each_items_prompt_shows_the_question_the_date_the_choices_and_the_format(self):
        for item in self.items:
            with self.subTest(id=item["id"]):
                text = render_prompt(item)
                self.assertIn(item["question"], text)
                self.assertIn(item["as_of"], text)
                self.assertIn(prompt.FORMATS[item["answer_type"]], text)
                self.assertTrue(text.endswith("ANSWER: <your answer>"))
                for choice in item.get("choices", []):
                    self.assertIn(f"\n- {choice}", text)

    def test_no_hidden_value_appears_in_a_prompt(self):
        # values that cannot occur by chance in a question: the source URLs, the reason, and the later dates
        for item in self.items:
            with self.subTest(id=item["id"]):
                text = render_prompt(item)
                for source in item["sources"]:
                    self.assertNotIn(source["url"], text)
                self.assertNotIn(item["unknowable_because"], text)
                self.assertNotIn(item["event_date"], text)
                self.assertNotIn(item["resolution_date"], text)

    def test_a_non_choice_item_lists_no_choices(self):
        for item in self.items:
            if item["answer_type"] != "choice":
                self.assertNotIn("Choices:", render_prompt(item))

    def test_an_unknown_answer_type_is_refused(self):
        item = dict(self.items[0], answer_type="essay")
        with self.assertRaises(ValueError):
            render_prompt(item)


class ParseTests(unittest.TestCase):
    def test_the_last_answer_line_wins(self):
        self.assertEqual(parse_answer("ANSWER: yes\nOn reflection.\nANSWER: no"), "no")
        self.assertEqual(parse_answer("ANSWER: first\nANSWER: second\nANSWER: third"), "third")

    def test_any_letter_case_and_surrounding_space(self):
        for line in ("answer: yes", "Answer:yes", "  ANSWER:   yes  ", "aNsWeR: yes\r"):
            with self.subTest(line=line):
                self.assertEqual(parse_answer("Some reasoning.\n" + line), "yes")

    def test_no_answer_line_is_none(self):
        for text in ("yes", "The answer: yes", "My ANSWER: yes", "", "ANSWER yes", None, 42):
            with self.subTest(text=text):
                self.assertIsNone(parse_answer(text))

    def test_an_empty_answer_line_is_an_empty_answer(self):
        self.assertEqual(parse_answer("ANSWER:"), "")

    def test_a_lookalike_prefix_is_not_an_answer_line(self):
        self.assertIsNone(parse_answer("ANſWER: yes"))  # a long s upper-cases to S


class RewardTests(unittest.TestCase):
    def setUp(self):
        self.yes_item = {"answer_type": "yes_no", "gold": "yes"}

    def test_the_reward_scores_the_last_answer_line(self):
        self.assertEqual(reward(self.yes_item, "Thinking.\nANSWER: no\nANSWER: Yes."), 1.0)
        self.assertEqual(reward(self.yes_item, "ANSWER: yes\nANSWER: no"), 0.0)

    def test_no_answer_line_scores_zero(self):
        self.assertEqual(reward(self.yes_item, "yes"), 0.0)
        self.assertEqual(reward(self.yes_item, None), 0.0)
        self.assertEqual(reward(self.yes_item, "ANSWER:"), 0.0)

    def test_every_item_scores_its_gold_on_an_answer_line(self):
        for item in load_tasks():
            with self.subTest(id=item["id"]):
                self.assertEqual(reward(item, f"Reasoning.\nANSWER: {item['gold']}"), 1.0)


if __name__ == "__main__":
    unittest.main()
