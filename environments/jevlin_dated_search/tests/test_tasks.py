# SPDX-License-Identifier: Apache-2.0
"""The shipped task file: it is the copy rule's output, no page text ships, and every item is well formed.

With JEVLIN_TASK_SET_DIR set to a folder holding the full task-set file (`tasks.jsonl`), one more test runs the
copy on it and compares the result with the shipped file."""
import datetime as dt
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import unittest
from contextlib import redirect_stdout

from jevlin_dated_search import scoring
from jevlin_dated_search.tasks import (
    DATA_FILE,
    KEPT_FIELDS,
    cutoff_of,
    dump_line,
    kept_fields,
    load_tasks,
    public_item,
    read_jsonl,
    render_file,
)

ENV_ROOT = pathlib.Path(__file__).resolve().parent.parent
TASK_SET_DIR = os.environ.get("JEVLIN_TASK_SET_DIR")
DROPPED_SOURCE_FIELDS = ("evidence", "fetched_at_utc", "http_status")
EXPECTED_COUNT = 46


def full_item(**overrides):
    """An invented item in the full task-set form: every source has a fetch record and a short quotation."""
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
        "sources": [
            {"url": "https://example.org/page", "fetched_at_utc": "2026-12-10T07:00:00Z", "http_status": 200,
             "evidence": "An invented quotation."}
        ],
        "verified": True,
    }
    item.update(overrides)
    return item


def file_text():
    with open(DATA_FILE, encoding="utf-8") as handle:  # text mode: a checkout with CRLF line ends reads the same
        return handle.read()


class CopyRuleTests(unittest.TestCase):
    def test_the_shipped_file_is_the_copy_rule_applied_to_its_own_items(self):
        items = load_tasks()
        self.assertEqual("".join(dump_line(kept_fields(item)) for item in items), file_text())

    def test_the_copy_keeps_the_task_fields_in_order_and_only_each_sources_url(self):
        out = public_item(full_item())
        self.assertEqual(
            list(out),
            ["id", "question", "answer_type", "gold", "category", "as_of", "event_date", "resolution_date",
             "unknowable_because", "sources"],
        )
        self.assertEqual(out["sources"], [{"url": "https://example.org/page"}])
        self.assertNotIn("verified", out)
        self.assertNotIn("An invented quotation.", dump_line(out))

    def test_choices_and_tolerance_are_kept_where_present(self):
        choice = public_item(full_item(answer_type="choice", choices=["A one", "B two"], gold="A one"))
        self.assertEqual(list(choice)[:5], ["id", "question", "answer_type", "choices", "gold"])
        number = public_item(full_item(answer_type="number", gold=3.0, tolerance={"abs": 0.05}))
        self.assertEqual(list(number)[3:5], ["gold", "tolerance"])

    def test_the_copy_refuses_what_it_cannot_copy_faithfully(self):
        with self.assertRaisesRegex(ValueError, "verified"):
            public_item(full_item(verified=False))
        item = full_item()
        del item["as_of"]
        with self.assertRaisesRegex(ValueError, "as_of"):
            public_item(item)
        with self.assertRaisesRegex(ValueError, "https URL"):
            public_item(full_item(sources=[{"evidence": "An invented quotation."}]))
        with self.assertRaisesRegex(ValueError, "non-empty list"):
            public_item(full_item(sources=[]))

    def test_the_copy_script_writes_the_rule_output(self):
        spec = importlib.util.spec_from_file_location("copy_tasks_under_test", ENV_ROOT / "scripts" / "copy_tasks.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        with tempfile.TemporaryDirectory() as tmp:
            source = pathlib.Path(tmp) / "full.jsonl"
            dest = pathlib.Path(tmp) / "public.jsonl"
            items = [full_item(), full_item(id="rlpub-901", answer_type="year", gold=1987)]
            source.write_text("".join(json.dumps(i) + "\n" for i in items), encoding="utf-8")
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(script.main(["copy_tasks.py", str(source), str(dest)]), 0)
            self.assertEqual(out.getvalue(), "copied 2 items\n")
            self.assertEqual(dest.read_text(encoding="utf-8"), render_file(items))
            self.assertEqual(script.main(["copy_tasks.py"]), 2)

    @unittest.skipUnless(TASK_SET_DIR, "set JEVLIN_TASK_SET_DIR to compare with the full task-set file")
    def test_the_shipped_file_is_the_copy_of_the_full_task_set(self):
        source = read_jsonl(pathlib.Path(TASK_SET_DIR) / "tasks.jsonl")
        self.assertEqual(render_file(source), file_text())


class NoPageTextTests(unittest.TestCase):
    def test_no_item_or_source_carries_a_field_outside_the_copy_rule(self):
        for item in load_tasks():
            with self.subTest(id=item["id"]):
                self.assertLessEqual(set(item), set(KEPT_FIELDS))
                for source in item["sources"]:
                    self.assertEqual(list(source), ["url"])
                    self.assertTrue(source["url"].startswith("https://"))

    def test_the_file_names_no_dropped_key(self):
        text = file_text()
        for key in (*DROPPED_SOURCE_FIELDS, "verified"):
            self.assertNotIn(f'"{key}"', text)


class ItemTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items = load_tasks()

    def test_the_count_and_the_ids(self):
        ids = [item["id"] for item in self.items]
        self.assertEqual(len(ids), EXPECTED_COUNT)
        self.assertEqual(ids, sorted(set(ids)))
        self.assertTrue(all(i.startswith("rlpub-") and len(i) == 9 for i in ids))

    def test_the_fields_and_types(self):
        for item in self.items:
            with self.subTest(id=item["id"]):
                self.assertIn(item["answer_type"], scoring.ANSWER_TYPES)
                for field in ("question", "category", "unknowable_because"):
                    self.assertIsInstance(item[field], str)
                    self.assertTrue(item[field].strip())
                self.assertEqual("choices" in item, item["answer_type"] == "choice")
                self.assertEqual("tolerance" in item, item["answer_type"] == "number")
                if item["answer_type"] == "choice":
                    self.assertIn(item["gold"], item["choices"])
                    normed = [scoring.normalize(c) for c in item["choices"]]
                    self.assertEqual(len(normed), len(set(normed)))

    def test_the_dates(self):
        for item in self.items:
            with self.subTest(id=item["id"]):
                as_of, event, resolved = (dt.date.fromisoformat(item[f]) for f in ("as_of", "event_date", "resolution_date"))
                self.assertLess(as_of, event)
                self.assertLessEqual(event, resolved)
                self.assertEqual(cutoff_of(item), item["as_of"] + "T00:00:00Z")

    def test_golds_score_as_correct_and_wrong_answers_as_zero(self):
        for item in self.items:
            with self.subTest(id=item["id"]):
                gold = item["gold"]
                self.assertEqual(scoring.score(item, gold), 1.0)
                self.assertEqual(scoring.score(item, str(gold)), 1.0)
                kind = item["answer_type"]
                if kind == "yes_no":
                    wrong = "no" if gold == "yes" else "yes"
                elif kind == "choice":
                    wrong = next(c for c in item["choices"] if c != gold)
                elif kind == "number":
                    wrong = gold * 1.5 + 1
                else:
                    wrong = gold + 1
                self.assertEqual(scoring.score(item, wrong), 0.0)

    def test_the_usable_window_in_the_docs_matches_the_data(self):
        as_ofs = sorted(dt.date.fromisoformat(item["as_of"]) for item in self.items)
        first_end = (as_ofs[0] + dt.timedelta(days=365)).isoformat()
        last_end = (as_ofs[-1] + dt.timedelta(days=365)).isoformat()
        for doc in ("DATA.md", "README.md"):
            text = (ENV_ROOT / doc).read_text(encoding="utf-8")
            with self.subTest(doc=doc):
                self.assertIn(first_end, text)
                self.assertIn(last_end, text)
                self.assertIn(str(EXPECTED_COUNT), text)


class CutoffTests(unittest.TestCase):
    def test_a_cutoff_is_the_start_of_the_as_of_day_in_utc(self):
        self.assertEqual(cutoff_of({"as_of": "2026-02-28"}), "2026-02-28T00:00:00Z")

    def test_a_malformed_as_of_is_refused(self):
        for bad in ("20260228", "2026-2-28", "2026-02-30", "2026-02-28T00:00:00Z", 20260228, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cutoff_of({"as_of": bad})


if __name__ == "__main__":
    unittest.main()
