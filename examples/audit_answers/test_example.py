"""python3 -m unittest -v     Offline. The Jevlin tests run only if the client is installed, against a stand-in on this machine."""
import copy
import http.server
import io
import json
import os
import pathlib
import random
import re
import tempfile
import threading
import unittest

import audit

HERE = pathlib.Path(__file__).resolve().parent
ITEM = {"id": "q", "outcome": "Rivera", "results": [
    {"id": "r1", "site": "A", "title": "News Network projects Rivera will win", "credits": ["News Network"]},
    {"id": "r2", "site": "B", "title": "Rivera wins", "credits": []}]}
SILENT = {"id": "s", "outcome": "Rivera", "results": [{"id": "r1", "site": "B", "title": "Rivera wins", "credits": []}]}


def ans(*credits, winner="Rivera"):
    return {"winner": winner, "called_by": [{"name": n, "results": r} for n, r in credits]}


class Score(unittest.TestCase):
    def check(self, item, answer, **want):
        got = audit.score(item, answer)
        for k, v in dict(outcome_right=True, unsupported=[], missed=[], exact=True, badly_cited=[]).items():
            self.assertEqual(got[k], want.get(k, v), k)

    def test_right(self): self.check(ITEM, ans(("News Network", ["r1"])))
    def test_empty_is_right_when_nobody_is_credited(self): self.check(SILENT, ans())
    def test_empty_misses_a_credit(self): self.check(ITEM, ans(), missed=["News Network"], exact=False)
    def test_publisher_added(self): self.check(SILENT, ans(("B", ["r1"])), unsupported=["B"], exact=False)
    def test_added_beside_a_right_one(self): self.check(ITEM, ans(("News Network", ["r1"]), ("B", ["r2"])), unsupported=["B"], exact=False)
    def test_right_name_wrong_citation_is_exact(self): self.check(ITEM, ans(("News Network", ["r2"])), badly_cited=["News Network"])
    def test_right_name_no_citation(self): self.check(ITEM, ans(("News Network", [])), badly_cited=["News Network"])
    def test_citing_everything_earns_nothing(self):
        a = ans(("News Network", ["r1", "r2"])); self.check(ITEM, a, badly_cited=["News Network"]); self.assertEqual(audit.reward(audit.score(ITEM, a)), 0.0)
    def test_a_second_entry_cannot_hide_a_bad_citation(self): self.check(ITEM, ans(("News Network", ["r1"]), ("News Network", ["r2"])), badly_cited=["News Network"])
    def test_unknown_result_id(self): self.check(ITEM, ans(("News Network", ["r9"])), badly_cited=["News Network"])
    def test_wrong_outcome_leaves_credits_alone(self): self.check(ITEM, ans(("News Network", ["r1"]), winner="Haldane"), outcome_right=False)

    def test_an_outcome_only_reward_cannot_tell_them_apart(self):
        a, b = audit.score(SILENT, ans()), audit.score(SILENT, ans(("B", ["r1"])))
        self.assertEqual(a["outcome_right"], b["outcome_right"])
        self.assertNotEqual(audit.reward(a), audit.reward(b))


class Report(unittest.TestCase):
    def setUp(self): self.data, self.items, self.records = audit.load(HERE / "items.json", HERE / "attempts.jsonl")

    def text(self, records=None, items=None):
        out = io.StringIO(); audit.report(self.data, items or self.items, self.records if records is None else records, out=lambda s: out.write(s + "\n")); return out.getvalue()

    def changed(self, keep=lambda r: True, **new):
        return [dict(r, **{k: v(r) for k, v in new.items()}) for r in copy.deepcopy(self.records) if keep(r)]

    def test_fixture(self):
        self.assertEqual(self.text(), (HERE / "expected-output.txt").read_text(encoding="utf-8"))
        self.assertIn("answers with an unsupported credit: fewer on 4, same on 0, more on 0\nanswers missing a credit:           fewer on 0, same on 3, more on 1", self.text())

    # The direction of the change comes from BASELINE and INTERVENTION, never from the order of the file.
    def test_the_order_of_the_attempts_never_matters(self):
        want = self.text(); self.assertEqual(self.text(self.records[::-1]), want)
        for seed in range(200):
            r = self.records[:]; random.Random(seed).shuffle(r); self.assertEqual(self.text(r), want)

    def test_swapping_the_two_wordings_reverses_the_direction(self):
        swap = {"original": "clarified", "clarified": "original"}; got = self.text(self.changed(group_id=lambda r: swap[r["group_id"]]))
        self.assertIn("answers with an unsupported credit: fewer on 0, same on 0, more on 4", got); self.assertIn("answers missing a credit:           fewer on 1, same on 3, more on 0", got)

    # A wording whose answers can't be read stays in the report.
    def test_a_wording_with_no_readable_answer_is_kept(self):
        for group, other in (("clarified", "0 of 12    12 of 12"), ("original", "12 of 12     0 of 12")):
            records = self.changed(answer=lambda r: None if r["group_id"] == group else r["answer"]); got = self.text(records)
            self.assertEqual(self.text(records[::-1]), got)
            lines = got.splitlines(); self.assertEqual(lines[0].split(), ["Attempts", "original", "clarified"]); self.assertEqual(" ".join(lines[1].split()), "could not be read " + " ".join(other.split()))
            self.assertEqual(sum("n/a" in x for x in lines), 7); self.assertNotIn("of 0", got)                      # five scores and two kinds of evidence
            self.assertIn(f"not available: no readable answers for {group}\n", got); self.assertNotIn("fewer on", got)
            self.assertIn("Unreadable answers are left out here", got); self.assertIn(f"{group}: attempts earn different rewards on 0 of 4 questions", got)

    def test_nothing_can_be_read(self):
        got = self.text(self.changed(answer=lambda r: "I could not tell.")); self.assertIn("not available: no readable answers for original, no readable answers for clarified\n", got); self.assertNotIn("of 0", got)

    def test_one_wording_only(self):
        for only, missing in (("original", "clarified"), ("clarified", "original")):
            got = self.text(self.changed(lambda r: r["group_id"] == only)); self.assertIn(f"not available: no attempts for {missing}\n", got); self.assertEqual(got.splitlines()[0].split(), ["Attempts", only])
        got = self.text(self.changed(group_id=lambda r: {"original": "old", "clarified": "new"}[r["group_id"]])); self.assertIn("not available: no attempts for original, no attempts for clarified\n", got); self.assertEqual(got.splitlines()[0].split(), ["Attempts", "new", "old"])

    def test_a_third_wording_gets_a_column_and_changes_no_comparison(self):
        extra = [dict(r, group_id="a much longer name", rollout_id=r["rollout_id"] + ".x") for r in self.records if r["group_id"] == "original"]
        a, b = self.text(extra + self.records), self.text(self.records + extra); self.assertEqual(a, b)
        self.assertTrue(a.splitlines()[0].split("  ")[-1] == "a much longer name"); self.assertIn("answers with an unsupported credit: fewer on 4, same on 0, more on 0", a)

    def test_columns_have_a_fixed_order(self):
        extra = [dict(self.records[0], group_id=g, rollout_id=g) for g in ("f", "b", "e", "a", "d", "c")]
        self.assertEqual(self.text(extra + self.records).splitlines()[0].split(), ["Attempts", "original", "clarified", "a", "b", "c", "d", "e", "f"])

    def test_only_shared_questions_are_compared(self):
        some = self.text(self.changed(lambda r: r["group_id"] == "original" or r["question_id"] == "casterby-mayor"))
        self.assertIn("compared on 1 of 4 questions\nanswers with an unsupported credit: fewer on 1, same on 0, more on 0\nanswers missing a credit:           fewer on 0, same on 0, more on 1", some)
        none = self.text(self.changed(lambda r: (r["group_id"] == "original") == (r["question_id"] == "casterby-mayor"))); self.assertIn("not available: no question has a readable answer under both", none)

    def test_some_unreadable_answers(self):
        got = self.text(self.changed(answer=lambda r: None if r["rollout_id"] == "northfold-governor.clarified.1" else r["answer"]))
        self.assertRegex(got, r"could not be read +0 of 12 +1 of 12\n"); self.assertRegex(got, r"outcome right +12 of 12 +11 of 11\n"); self.assertIn("which can flatter a wording", got)
        self.assertIn("clarified: attempts earn different rewards on 4 of 4 questions", got)                          # it earns 0, the other two earn 1

    def test_unequal_attempts_are_left_out(self):
        got = self.text(self.changed(lambda r: r["question_id"] != "northfold-governor" or r["group_id"] == "original" or r["rollout_id"].endswith(".1")))
        self.assertIn("compared on 3 of 4 questions\nleft out: 1 with more readable answers under one wording", got); self.assertIn("answers with an unsupported credit: fewer on 3, same on 0, more on 0", got)
        few = self.text(self.changed(lambda r: r["group_id"] == "original" or r["rollout_id"].endswith(".1"))); self.assertIn("compared on 0 of 4 questions\nleft out: 4", few); self.assertNotIn("fewer on", few)

    def test_only_the_compared_wordings_trigger_the_warning(self):
        extra = [dict(r, group_id="third", rollout_id=r["rollout_id"] + ".x", answer=None) for r in self.records if r["group_id"] == "original"]
        got = self.text(self.records + extra); self.assertNotIn("flatter a wording", got); self.assertRegex(got, r"could not be read +0 of 12 +0 of 12 +12 of 12")

    def test_labels_must_match_the_evidence_shown(self):
        other = "[r1] Elsewhere | A bakery opens\n[r2] Elsewhere | Rain is expected\n[r3] Elsewhere | A match is drawn"
        self.refuses("the labels don't match the evidence", self.changed(evidence=lambda r: other))
        q = self.records[0]["question_id"]; i = self.items[q]; a, b = i["results"][:2]
        self.refuses(f"{q}: the labels don't match", items=dict(self.items, **{q: dict(i, results=i["results"][:-1])}))
        self.refuses(f"{q}: the labels don't match", items=dict(self.items, **{q: dict(i, results=[dict(a, title=b["title"]), dict(b, title=a["title"])] + i["results"][2:])}))
        self.assertEqual(self.text(items=dict(self.items, **{q: dict(i, results=i["results"][::-1])})), self.text())

    def test_the_word_rule_needs_names_and_ignores_case(self):
        want = self.text(); old, audit.WINNING_WORDS = audit.WINNING_WORDS, tuple(w.upper() for w in audit.WINNING_WORDS)
        try: self.assertEqual(self.text(), want)
        finally: audit.WINNING_WORDS = old
        old, audit.WINNING_WORDS = audit.WINNING_WORDS, "wins"
        try: self.assertEqual([len(audit.word_rule({"outcome": "x", "results": [{"id": "r1", "title": x}]}, ["News Network"])["called_by"]) for x in ("News Network: Rivera wins", "News Network in brief")], [1, 0])
        finally: audit.WINNING_WORDS = old
        for bad in (dict(words=("approved",)), dict(known=["Nobody Here"])):     # it matched nothing, so it has no score
            old, keep = audit.WINNING_WORDS, self.data; audit.WINNING_WORDS, self.data = bad.get("words", old), dict(keep, known_names=bad.get("known", keep["known_names"]))
            try: self.assertIn("word rule, no model: n/a, it matched no title: check WINNING_WORDS and known_names", self.text())
            finally: audit.WINNING_WORDS, self.data = old, keep
        self.data = {}; self.assertIn("word rule, no model: n/a, items.json has no known_names", self.text())

    def test_other_ids_work_too(self):
        plain = lambda s: re.sub(r"^\[r(\d+)\]", r"[\1]", s, flags=re.M)
        items = {q: dict(i, results=[dict(x, id=x["id"][1:]) for x in i["results"]]) for q, i in self.items.items()}
        cut = lambda a: dict(a, called_by=[dict(c, results=[x[1:] for x in c["results"]]) for c in a["called_by"]])
        self.assertEqual(self.text(self.changed(evidence=lambda r: plain(r["evidence"]), answer=lambda r: cut(r["answer"])), items), self.text())

    def test_prompts_may_be_lists(self): self.assertEqual(self.text(self.changed(prompt=lambda r: [{"role": "user", "content": r["group_id"]}])), self.text())

    def test_a_single_attempt_says_nothing_about_spread(self):
        self.assertIn("original: n/a, no question has two attempts", self.text(self.changed(lambda r: r["rollout_id"].endswith(".1"))))

    def test_a_null_name_credits_nobody(self):
        a = ans((None, ["r1"])); self.assertTrue(audit.well_formed(a)); self.assertTrue(audit.score(SILENT, a)["exact"]); self.assertEqual(audit.score(ITEM, a)["missed"], ["News Network"])

    def test_malformed_answers(self):
        for bad in (None, "text", [], {}, {"winner": "Rivera"}, {"winner": "Rivera", "called_by": None}, {"winner": "Rivera", "called_by": "News Network"}, {"called_by": []}, {"winner": "Rivera", "called_by": ["News Network"]},
                    {"winner": "Rivera", "called_by": [{"name": "News Network"}]}, {"winner": "Rivera", "called_by": [{"results": ["r1"]}]}, ans((7, ["r1"])), ans(("News Network", "r1")), ans(("News Network", [1])), ans(("News Network", [{"id": "r1"}]))):
            self.assertFalse(audit.well_formed(bad), bad)
        self.assertTrue(audit.well_formed(ans())); self.assertTrue(audit.well_formed(ans(("News Network", ["r1"]))))

    def refuses(self, words, records=None, items=None):
        for r in (records or self.records, (records or self.records)[::-1]):
            with self.assertRaises(SystemExit) as e: self.text(r, items)
            self.assertIn(words, str(e.exception))

    def test_misleading_attempts_are_refused_in_any_order(self):
        self.refuses("saved more than once: casterby-mayor.original.1, eastmere-house.original.1", self.records + [r for r in self.records if r["rollout_id"] in ("eastmere-house.original.1", "casterby-mayor.original.1")])
        self.refuses("different evidence for eastmere-house", self.changed(evidence=lambda r: r["evidence"] + ("!" if r["rollout_id"] == "eastmere-house.clarified.2" else "")))
        self.refuses("different prompts under one wording for eastmere-house (clarified)", self.changed(prompt=lambda r: "Another question" if r["rollout_id"] == "eastmere-house.clarified.2" else r.get("prompt")))
        self.refuses("no labels for eastmere-house", items={q: i for q, i in self.items.items() if q != "eastmere-house"})

    def test_loading(self):
        line = {"question_id": "s", "group_id": "a", "rollout_id": "s.a.1", "evidence": "Rivera\u2028wins\u0085", "answer": ans()}
        with tempfile.TemporaryDirectory() as d:
            i, a = os.path.join(d, "i.json"), os.path.join(d, "a.jsonl")
            def load(items, *lines):
                with open(i, "w", encoding="utf-8") as f: json.dump({"items": items}, f)
                with open(a, "w", encoding="utf-8") as f: f.write("".join((x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)) + "\n" for x in lines))
                return audit.load(i, a)[2]
            def refused(words, items, *lines):
                with self.assertRaises(SystemExit) as e: load(items, *lines)
                self.assertIn(words, str(e.exception))
            self.assertEqual(load([SILENT], line, "", line), [line, line])                                             # a title may hold a line separator
            refused("line 2 is not JSON", [SILENT], line, json.dumps(line)[:-9])
            for k in ("question_id", "group_id", "rollout_id", "evidence"): refused("line 1 needs", [SILENT], {x: v for x, v in line.items() if x != k}); refused("line 1 needs", [SILENT], dict(line, **{k: None}))
            refused("line 1 needs", [SILENT], "[]"); refused("needs an id and a title", [dict(SILENT, results=[dict(SILENT["results"][0], id=1)])], line); refused("needs an id and a title", [dict(SILENT, results=[{"id": "r1", "credits": []}])], line); refused("needs an id and a title", [dict(SILENT, results=[dict(SILENT["results"][0], title=" ")])], line)
            with open(i, "w", encoding="utf-8") as f: json.dump({"known_names": "News Network", "items": [SILENT]}, f)
            with self.assertRaises(SystemExit) as e: audit.load(i, a)
            self.assertIn("known_names needs a list", str(e.exception))
            for bad in ({"items": None}, {"questions": []}, []):
                with open(i, "w", encoding="utf-8") as f: json.dump(bad, f)
                with self.assertRaises(SystemExit) as e: audit.load(i, a)
                self.assertIn("needs a list called items", str(e.exception))
            with open(i, "w", encoding="utf-8") as f: f.write("{")
            with self.assertRaises(SystemExit) as e: audit.load(i, a)
            self.assertIn("is not JSON", str(e.exception))
            for k in ("id", "outcome", "results"): refused("every question needs id, outcome and results", [{x if x != k else "finding": v for x, v in SILENT.items()}], line)
            refused("every question needs", [dict(SILENT, results=["r1"])], line); refused("every question needs", ["s"], line)
            refused("two questions called s", [SILENT, SILENT], line); refused("two results share an id", [dict(SILENT, results=SILENT["results"] * 2)], line)
            for bad in ("News Network", None, [""], [None], [7]): refused("needs a list of credits", [dict(SILENT, results=[dict(SILENT["results"][0], credits=bad)])], line)

    def test_the_attempts_were_shown_the_items_evidence(self):
        for r in self.records: self.assertEqual(r["evidence"], audit.render(self.items[r["question_id"]]))

    def test_labels_never_reach_the_model(self):
        self.assertEqual(audit.render(ITEM), "[r1] A | News Network projects Rivera will win\n[r2] B | Rivera wins")


try:
    import jevlin
    import record_with_jevlin as rec
except ImportError:
    jevlin = None


class StandIn(http.server.BaseHTTPRequestHandler):
    """Answers with the field names of the service's own contract. It invents every value."""
    seen = []
    def log_message(self, *a): pass

    def reply(self, body, kind="application/json"):
        raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"]))); self.seen.append((self.path, body))
        if self.path == "/v1/search":
            pages = [{"result_id": "r_" + "0" * 32, "source_id": "s_" + str(n) * 32, "url": f"https://example.com/{n}", "domain": "example.com", "title": t, "best_rank": n,
                      "found_by": [{"provider": "example", "rank": n}]} for n, t in ((1, "Rivera wins Eastmere Senate race"), (2, "What Rivera's win means"))]
            return self.reply({"request_id": "00000000-0000-7000-8000-000000000000", "query": body["query"], "chosen": -1, "candidates": [], "signals": {}, "decision": {},
                               "usage": {"cost_micros": 0, "latency_ms": 1, "cache_hit": False}, "merged": pages})
        self.reply({"stored": True, "question_id": body["question_id"], "group_id": body["group_id"], "rollout_id": body["rollout_id"],
                    "stored_at": "2026-12-29T00:00:00Z", "expires_at": "2027-01-28T00:00:00Z"})

    def do_GET(self):
        self.seen.append((self.path, None)); lines = []
        for path, b in self.seen:
            if path == "/v1/rollouts/outcome":
                steps = [{"kind": "search", "trace_id": "t", "at": "2026-12-29T00:00:00Z", "query": q["query"], "as_of": None, "cost_micros": 0, "latency_ms": 1, "cache_hit": False,
                          "document": {}} for p, q in self.seen if p == "/v1/search" and q["rollout"]["rollout_id"] == b["rollout_id"]]
                lines.append(dict(b, kind="rollout", has_outcome=True, steps=steps))
        self.reply("\n".join(json.dumps(x) for x in lines + [{"kind": "end", "rollouts": len(lines), "next_cursor": ""}]) + "\n", "application/x-ndjson")


@unittest.skipUnless(jevlin, "the Jevlin client is not installed")
class Record(unittest.TestCase):
    def test_a_reply_that_cannot_be_read_is_kept(self):
        a = rec.replay(lambda p, e: "I could not tell.", {"question_id": "q", "evidence": "x"}, "new", "clarified", 1)
        self.assertEqual((a["reply"], a["answer"]), ("I could not tell.", None)); self.assertFalse(audit.well_formed(a["answer"]))

    def test_a_reply_that_is_not_text_or_json(self):
        for reply in (None, 7, "", "I could not tell.", "{broken"): self.assertIsNone(rec.parse(reply))

    def test_record_replay_and_read_back(self):
        StandIn.seen = []; server = http.server.HTTPServer(("127.0.0.1", 0), StandIn); threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        client = jevlin.Client(f"http://127.0.0.1:{server.server_port}", jevlin.Secret("sr-" + "0" * 43), allow_custom_base_url=True, allow_loopback=True)
        shown = []
        def ask_model(prompt, evidence): shown.append((prompt, evidence)); return "Here it is: " + json.dumps(ans(("example.com", ["r1"])) if prompt == "old" else ans())
        first = rec.record(client, ask_model, "eastmere-senate", ["Eastmere Senate race winner", "who called Eastmere"], "old", 1)
        tries = [first, rec.replay(ask_model, first, "old", "original", 2), rec.replay(ask_model, first, "new", "clarified", 1)]
        self.assertEqual(shown, [("old", first["evidence"]), ("old", first["evidence"]), ("new", first["evidence"])])
        self.assertEqual(first["evidence"], "[r1] https://example.com/1 | Rivera wins Eastmere Senate race\n[r2] https://example.com/2 | What Rivera's win means\n"
                         "[r3] https://example.com/1 | Rivera wins Eastmere Senate race\n[r4] https://example.com/2 | What Rivera's win means")
        self.assertEqual(first["answer"], ans(("example.com", ["r1"]))); self.assertTrue(first["reply"].startswith("Here it is: "))
        self.assertEqual([(t["prompt"], t["rollout_id"]) for t in tries], [("old", "eastmere-senate.original.1"), ("old", "eastmere-senate.original.2"), ("new", "eastmere-senate.clarified.1")])
        self.assertEqual([p for p, _ in StandIn.seen], ["/v1/search"] * 2)          # the replays searched nothing
        for _, b in StandIn.seen: self.assertEqual(b["rollout"], {"question_id": "eastmere-senate", "group_id": "original", "rollout_id": "eastmere-senate.original.1"})
        # what was recorded goes straight into the scorer
        item = {"id": "eastmere-senate", "outcome": "Rivera", "results": [{"id": "r1", "site": "", "title": "Rivera wins", "credits": []}, {"id": "r2", "site": "", "title": "What Rivera's win means", "credits": []}, {"id": "r3", "site": "", "title": "Rivera wins", "credits": []}, {"id": "r4", "site": "", "title": "example.com/2", "credits": []}]}
        with tempfile.TemporaryDirectory() as d:
            for t in tries: rec.save(os.path.join(d, "attempts.jsonl"), t)
            with open(os.path.join(d, "items.json"), "w") as f: json.dump({"items": [item]}, f)
            data, items, records = audit.load(os.path.join(d, "items.json"), os.path.join(d, "attempts.jsonl")); self.assertEqual(records, tries)
            out = []; audit.report(data, items, records, out=out.append); self.assertIn("with an unsupported credit".ljust(27) + "2 of 2".rjust(11) + "0 of 1".rjust(11), out)
        for t in tries: self.assertTrue(rec.send_outcome(client, t, {"winner": "Rivera", "called_by": []}, audit.reward(audit.score(item, t["answer"]))).stored)
        self.assertEqual(list(rec.read_back(client, "eastmere-senate")), [("eastmere-senate.original.1", ans(("example.com", ["r1"])), 0.0, ["Eastmere Senate race winner", "who called Eastmere"]), ("eastmere-senate.original.2", ans(("example.com", ["r1"])), 0.0, []), ("eastmere-senate.clarified.1", ans(), 1.0, [])])
        sent = [b for p, b in StandIn.seen if p == "/v1/rollouts/outcome"]
        self.assertEqual(sent[2], {"question_id": "eastmere-senate", "group_id": "clarified", "rollout_id": "eastmere-senate.clarified.1", "answer": ans(), "outcome": {"winner": "Rivera", "called_by": []}, "reward": 1.0})


if __name__ == "__main__":
    unittest.main()
