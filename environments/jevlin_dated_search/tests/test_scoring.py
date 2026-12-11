# SPDX-License-Identifier: Apache-2.0
"""The scorer: the task set's own scoring cases for each answer type, run against `jevlin_dated_search.scoring`.

With JEVLIN_TASK_SET_DIR set to a folder holding the task set's reference `checker.py`, a parity test also checks
that every scoring function here is the reference's, unchanged, and gives the same score on every case.
"""
import importlib.util
import inspect
import os
import pathlib
import unittest

from jevlin_dated_search import scoring


def make_item(**overrides):
    item = {
        "id": "rlpub-900",
        "question": "Did the example event happen on 1 March 2026?",
        "answer_type": "yes_no",
        "gold": "yes",
        "category": "test",
        "as_of": "2026-01-15",
        "event_date": "2026-03-01",
        "resolution_date": "2026-03-02",
        "unknowable_because": "It had not happened yet.",
        "sources": [{"url": "https://example.org/page"}],
    }
    item.update(overrides)
    return item


YES = make_item(gold="yes")
NO = make_item(gold="no")
CHOICE = make_item(answer_type="choice", gold="António José Seguro",
                   choices=["António José Seguro", "André Ventura", "Paris Saint-Germain", "People's Party"])
NUM_ABS = make_item(answer_type="number", gold=3.75, tolerance={"abs": 0.001})
NUM_CPI = make_item(answer_type="number", gold=3.0, tolerance={"abs": 0.05})
NUM_REL = make_item(answer_type="number", gold=406771, tolerance={"rel": 0.002})
NUM_EXACT = make_item(answer_type="number", gold=316, tolerance={"abs": 0})
YEAR = make_item(answer_type="year", gold=1987)


class YesNoTests(unittest.TestCase):
    def test_plain_and_case_and_punctuation(self):
        for answer in ("yes", "Yes", " YES ", "yes.", "Yes!", '"yes"'):
            self.assertEqual(scoring.score(YES, answer), 1.0, answer)
        for answer in ("no", "No.", " NO "):
            self.assertEqual(scoring.score(NO, answer), 1.0, answer)

    def test_synonyms(self):
        for answer in ("true", "True", "y", "Y", True):
            self.assertEqual(scoring.score(YES, answer), 1.0, answer)
        for answer in ("false", "FALSE", "n", False):
            self.assertEqual(scoring.score(NO, answer), 1.0, answer)

    def test_wrong_or_unclear(self):
        for answer in ("no", "false", "maybe", "", "yes and no", "yes, it did", None):
            self.assertEqual(scoring.score(YES, answer), 0.0, answer)
        self.assertEqual(scoring.score(NO, "yes"), 0.0)


class ChoiceTests(unittest.TestCase):
    def test_exact_after_normalisation(self):
        for answer in ("António José Seguro", "antónio josé seguro", "  Antonio Jose Seguro ",
                       "ANTONIO JOSE SEGURO."):
            self.assertEqual(scoring.score(CHOICE, answer), 1.0, answer)

    def test_hyphen_and_apostrophe(self):
        item = dict(CHOICE, gold="Paris Saint-Germain")
        self.assertEqual(scoring.score(item, "Paris Saint Germain"), 1.0)
        self.assertEqual(scoring.score(item, "paris saint-germain"), 1.0)
        item = dict(CHOICE, gold="People's Party")
        self.assertEqual(scoring.score(item, "Peoples Party"), 1.0)
        self.assertEqual(scoring.score(item, "People’s Party"), 1.0)

    def test_other_choice_or_partial_is_wrong(self):
        for answer in ("André Ventura", "Seguro", "António José Seguro won", "", None):
            self.assertEqual(scoring.score(CHOICE, answer), 0.0, answer)


class NumberTests(unittest.TestCase):
    def test_absolute_tolerance(self):
        for answer in ("3.75", 3.75, "3.75%", "3.750 percent"):
            self.assertEqual(scoring.score(NUM_ABS, answer), 1.0, answer)
        for answer in ("3.5", "3.76", "3.5 to 3.75", "", None, True):
            self.assertEqual(scoring.score(NUM_ABS, answer), 0.0, answer)

    def test_cpi_tolerance_edges(self):
        self.assertEqual(scoring.score(NUM_CPI, "3"), 1.0)
        self.assertEqual(scoring.score(NUM_CPI, "3.05"), 1.0)
        self.assertEqual(scoring.score(NUM_CPI, "2.95%"), 1.0)
        self.assertEqual(scoring.score(NUM_CPI, "3.1"), 0.0)

    def test_relative_tolerance_and_separators(self):
        for answer in ("406771", "406,771 km", "406 771", 406000, "407500"):
            self.assertEqual(scoring.score(NUM_REL, answer), 1.0, answer)
        for answer in ("400000", "252,756", "252,756 miles (406,771 km)"):
            self.assertEqual(scoring.score(NUM_REL, answer), 0.0, answer)

    def test_exact_integer(self):
        self.assertEqual(scoring.score(NUM_EXACT, "316"), 1.0)
        self.assertEqual(scoring.score(NUM_EXACT, "316 seats"), 1.0)
        self.assertEqual(scoring.score(NUM_EXACT, "315"), 0.0)
        self.assertEqual(scoring.score(NUM_EXACT, "316 of 465"), 0.0)


class YearTests(unittest.TestCase):
    def test_exact_year(self):
        for answer in ("1987", 1987, "born in 1987", "February 9, 1987", "1987."):
            self.assertEqual(scoring.score(YEAR, answer), 1.0, answer)
        for answer in ("1986", "87", "1987 or 1988", "19870", 1987.5, "", None):
            self.assertEqual(scoring.score(YEAR, answer), 0.0, answer)



SCORING_CLASSES = (YesNoTests, ChoiceTests, NumberTests, YearTests)
SCORING_FUNCTIONS = ("normalize", "parse_yes_no", "parse_number", "parse_year", "within_tolerance", "is_correct", "score")
TASK_SET_DIR = os.environ.get("JEVLIN_TASK_SET_DIR")


def load_reference():
    path = pathlib.Path(TASK_SET_DIR) / "checker.py"
    spec = importlib.util.spec_from_file_location("reference_checker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(TASK_SET_DIR, "set JEVLIN_TASK_SET_DIR to compare with the task set's reference checker")
class ReferenceParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reference = load_reference()

    def test_every_scoring_function_is_the_reference_unchanged(self):
        for name in SCORING_FUNCTIONS:
            with self.subTest(name=name):
                self.assertEqual(inspect.getsource(getattr(scoring, name)), inspect.getsource(getattr(self.reference, name)))
        for name in ("ANSWER_TYPES", "YES_WORDS", "NO_WORDS", "_APOSTROPHES"):
            self.assertEqual(getattr(scoring, name), getattr(self.reference, name), name)
        for name in ("_NUMBER_RE", "_YEAR_TOKEN_RE"):
            self.assertEqual(getattr(scoring, name).pattern, getattr(self.reference, name).pattern, name)

    def test_the_reference_passes_the_same_cases(self):
        loader = unittest.TestLoader()
        suite = unittest.TestSuite(loader.loadTestsFromTestCase(c) for c in SCORING_CLASSES)
        result = unittest.TestResult()
        original = scoring.score
        scoring.score = self.reference.score
        try:
            suite.run(result)
        finally:
            scoring.score = original
        self.assertEqual((result.testsRun, result.failures, result.errors), (11, [], []))

    def test_the_same_score_on_every_task_and_answer(self):
        from jevlin_dated_search.tasks import load_tasks

        for item in load_tasks():
            answers = [item["gold"], str(item["gold"]), "", None, "yes", "no", "1987", "3.75%"]
            answers += item.get("choices", [])
            for answer in answers:
                with self.subTest(id=item["id"], answer=answer):
                    self.assertEqual(scoring.score(item, answer), self.reference.score(item, answer))


if __name__ == "__main__":
    unittest.main()
