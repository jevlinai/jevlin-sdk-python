#!/usr/bin/env python3
"""Audit answers your agent already gets right: score the outcome and every credit apart.

Standard library only. Calls no model, no search engine and no Jevlin.

  python3 audit.py                        the invented example beside this file
  python3 audit.py items.json attempts.jsonl

items.json      each question's right outcome, and its results with your labels: who each one credits
attempts.jsonl  one attempt a line: question_id, group_id (which wording), rollout_id, evidence, answer
"""
import collections
import json
import pathlib
import re
import sys

# Rename these two for your own task: "finding" and "conducted_by", say, for clinical trials.
OUTCOME, CREDIT = "winner", "called_by"
# The two wordings to compare, by group_id. A change is always the second against the first.
BASELINE, INTERVENTION = "original", "clarified"
# The words that report an outcome in a title. Only the word rule uses them; replace them too.
WINNING_WORDS = ("wins", "will win", "elected")


def score(item, answer):
    """Compare one answer with the labelled evidence. Names must match exactly."""
    credits = {r["id"]: set(r["credits"]) for r in item["results"]}
    supported = set().union(*credits.values())   # every name the evidence credits
    given = [c for c in answer[CREDIT] if c["name"]]   # a null name credits nobody
    named = {c["name"] for c in given}
    badly = {c["name"] for c in given            # no citation, or a wrong one
             if not c["results"]
             or any(c["name"] not in credits.get(r, ()) for r in c["results"])}
    return {
        "outcome_right": answer[OUTCOME] == item["outcome"],
        "unsupported": sorted(named - supported),
        "missed": sorted(supported - named),
        "exact": named == supported,             # an empty list can be exact
        "badly_cited": sorted(badly & supported),
    }


def render(item):
    """The evidence as the model sees it. The labels are never in it."""
    return "\n".join(f"[{r['id']}] {r['site']} | {r['title']}" for r in item["results"])


def reward(s):
    """One possible reward: everything asked for is right. Yours is a decision, so write it down."""
    return float(s["outcome_right"] and s["exact"] and not s["badly_cited"])


def word_rule(item, known):
    """A simple rule with no model: credit any known name in a title that reports a win."""
    found, words = {}, [WINNING_WORDS] if isinstance(WINNING_WORDS, str) else WINNING_WORDS
    for r in item["results"]:
        if any(w.lower() in r["title"].lower() for w in words):
            for name in known:
                if name in r["title"]:
                    found.setdefault(name, []).append(r["id"])
    return {OUTCOME: item["outcome"], CREDIT: [{"name": n, "results": ids} for n, ids in found.items()]}


def well_formed(answer):
    """A dict with both fields, where every credit has a name (or null) and a list of result ids."""
    return (isinstance(answer, dict) and OUTCOME in answer and isinstance(answer.get(CREDIT), list)
            and all(isinstance(c, dict) and "name" in c and isinstance(c["name"], (str, type(None)))
                    and isinstance(c.get("results"), list)
                    and all(isinstance(r, str) for r in c["results"]) for c in answer[CREDIT]))


def stop(message):
    raise SystemExit("Stopped: " + message)


def text(value):
    return isinstance(value, str) and value.strip() != ""


def load(items_path, attempts_path):
    items, records = {}, []
    try:
        data = json.loads(pathlib.Path(items_path).read_text(encoding="utf-8"))
    except ValueError:
        stop(f"{items_path} is not JSON")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        stop(f"{items_path} needs a list called items")
    for i in data["items"]:
        if not (isinstance(i, dict) and text(i.get("id")) and "outcome" in i and isinstance(i.get("results"), list)
                and all(isinstance(r, dict) for r in i["results"])):
            stop(f"{items_path}: every question needs id, outcome and results. Keep those names, whatever your task")
        ids = [r.get("id") for r in i["results"]]
        if i["id"] in items:
            stop(f"{items_path} has two questions called {i['id']}")
        if len(set(ids)) != len(ids):
            stop(f"{i['id']}: two results share an id. Number them once across all its searches")
        if not all(isinstance(r.get("credits"), list) and all(map(text, r["credits"])) for r in i["results"]):
            stop(f"{i['id']}: every result needs a list of credits, each a name, or [] if it credits nobody")
        if not all(text(r.get("id")) and text(r.get("title")) for r in i["results"]):
            stop(f"{i['id']}: every result needs an id and a title. "
                 "If a page has no title, use other text from its line")
        items[i["id"]] = i
    if not isinstance(data.get("known_names", []), list):
        stop(f"{items_path}: known_names needs a list of names")
    for n, line in enumerate(pathlib.Path(attempts_path).read_text(encoding="utf-8").split("\n"), 1):
        if line.strip():
            try:
                r = json.loads(line)
            except ValueError:
                stop(f"{attempts_path}, line {n} is not JSON")
            needed = ("question_id", "group_id", "rollout_id", "evidence")
            if not isinstance(r, dict) or not all(isinstance(r.get(k), str) for k in needed):
                stop(f"{attempts_path}, line {n} needs {', '.join(needed)}, each as text")
            records.append(r)
    return data, items, records


def check(items, records):
    """Refuse input that would make the counts misleading."""
    unlabelled = {r["question_id"] for r in records} - set(items)
    if unlabelled:
        stop(f"no labels for {', '.join(sorted(unlabelled))}")
    saved = collections.Counter((r["question_id"], r["rollout_id"]) for r in records)
    twice = sorted(rollout for (_, rollout), n in saved.items() if n > 1)
    if twice:
        stop(f"saved more than once: {', '.join(twice)}")
    shown, asked = collections.defaultdict(set), collections.defaultdict(set)
    for r in records:
        shown[r["question_id"]].add(r["evidence"])
        asked[f"{r['question_id']} ({r['group_id']})"].add(json.dumps(r.get("prompt"), sort_keys=True))
    for what, texts in (("evidence for", shown), ("prompts under one wording for", asked)):
        mixed = sorted(k for k, v in texts.items() if len(v) > 1)
        if mixed:
            stop(f"attempts were shown different {what} {', '.join(mixed)}")
    for q in sorted(shown):   # one text each by now: is it the one that was labelled?
        cut, results = re.split(r"^\[([A-Za-z]*\d+)\]", min(shown[q]), flags=re.MULTILINE), items[q]["results"]
        said = dict(zip(cut[1::2], cut[2::2]))
        if len(cut) // 2 != len(results) or not all(r["id"] in said and r["title"] in said[r["id"]] for r in results):
            stop(f"{q}: the labels don't match the evidence. Each result needs a line that starts with its id, "
                 "as in [r1], and then its labelled title")


def of(part, whole):
    return f"{part} of {whole}" if whole else "n/a"


def report(data, items, records, out=print):
    """The order of the attempts never matters, and every wording that has attempts gets a column."""
    check(items, records)
    seen = {r["group_id"] for r in records}
    groups = [g for g in (BASELINE, INTERVENTION) if g in seen] + sorted(seen - {BASELINE, INTERVENTION})
    tries = {g: [r for r in records if r["group_id"] == g] for g in groups}
    read = {g: [(r["question_id"], score(items[r["question_id"]], r["answer"]))
                for r in tries[g] if well_formed(r.get("answer"))] for g in groups}
    unread = {g: len(tries[g]) - len(read[g]) for g in groups}
    width = max([11] + [len(g) + 2 for g in groups])

    def row(label, cells):
        out(f"{label:27}" + "".join(f"{c:>{width}}" for c in cells))

    row("Attempts", groups)
    row("could not be read", [of(unread[g], len(tries[g])) for g in groups])
    out("Of those that could be read")
    for label, key in (("outcome right", "outcome_right"), ("with an unsupported credit", "unsupported"),
                       ("missing a credit", "missed"), ("exactly the right credits", "exact"),
                       ("right name, wrong citation", "badly_cited")):
        row(label, [of(sum(bool(s[key]) for _, s in read[g]), len(read[g])) for g in groups])

    out("\nAnswers with an unsupported credit, by kind of evidence")
    credited = {q for q, i in items.items() if any(r["credits"] for r in i["results"])}
    for label, kind in (("nobody is credited", set(items) - credited), ("somebody is credited", credited)):
        part = {g: [s for q, s in read[g] if q in kind] for g in groups}
        row(label, [of(sum(bool(s["unsupported"]) for s in part[g]), len(part[g])) for g in groups])

    out(f"\n{INTERVENTION} against {BASELINE}, question by question")
    pair = (BASELINE, INTERVENTION)
    absent = [g for g in pair if not read.get(g)]
    rates = {g: collections.defaultdict(list) for g in pair}
    for g in rates:
        for q, s in read.get(g, []):
            rates[g][q].append(s)
    both = sorted(set(rates[BASELINE]) & set(rates[INTERVENTION]))
    even = [q for q in both if len(rates[BASELINE][q]) == len(rates[INTERVENTION][q])]
    if absent:
        why = {g: "readable answers" if g in seen else "attempts" for g in absent}
        out("not available: " + ", ".join(f"no {why[g]} for {g}" for g in absent))
    elif not both:
        out("not available: no question has a readable answer under both")
    else:
        out(f"compared on {of(len(even), len(items))} questions")
        if len(even) < len(both):   # with 10 answers against 1, chance alone would look like a change
            out(f"left out: {len(both) - len(even)} with more readable answers under one wording. Replay the rest")
        for label, key in (("answers with an unsupported credit", "unsupported"),
                           ("answers missing a credit", "missed")):
            count = {g: [sum(bool(s[key]) for s in rates[g][q]) for q in even] for g in pair}
            change = [after - before for before, after in zip(count[BASELINE], count[INTERVENTION])]
            fewer, more = sum(c < 0 for c in change), sum(c > 0 for c in change)
            if even:
                out(f"{label + ':':36}fewer on {fewer}, same on {len(even) - fewer - more}, more on {more}")
    if any(unread.get(g) for g in pair):
        out("Unreadable answers are left out here, which can flatter a wording. Read them first.")

    out("\nBefore you train (an unreadable answer earns 0)")
    for g in groups:
        earned = collections.defaultdict(list)
        for r in tries[g]:
            q, a = r["question_id"], r.get("answer")
            earned[q].append(reward(score(items[q], a)) if well_formed(a) else 0.0)
        several = [v for v in earned.values() if len(v) > 1]
        differ = sum(len(set(v)) > 1 for v in several)
        out(f"{g}: " + (f"attempts earn different rewards on {of(differ, len(several))} questions"
                         if several else "n/a, no question has two attempts"))
    known = data.get("known_names")
    guess = {q: word_rule(i, known or ()) for q, i in items.items()}
    right = [q for q, i in items.items() if score(i, guess[q])["exact"]]
    why = ("items.json has no known_names" if not known else
           "it matched no title: check WINNING_WORDS and known_names" if not any(a[CREDIT] for a in guess.values()) else
           "")
    out("word rule, no model: " + (f"exactly right on {of(len(right), len(items))} questions"
                                   if not why else "n/a, " + why))


if __name__ == "__main__":
    here = pathlib.Path(__file__).resolve().parent
    paths = sys.argv[1:] or [here / "items.json", here / "attempts.jsonl"]
    if len(paths) != 2:
        raise SystemExit(__doc__)
    report(*load(*paths))
