"""Record one attempt with Jevlin, then replay its evidence with any prompt.

Needs Python 3.11 or later, the Jevlin client 0.3.0 or later (pip install jevlin) and JEVLIN_API_KEY.
A search is billed. `ask_model(prompt, evidence)` is yours: any model, returning its reply as text.

  client = jevlin.Client()
  first = record(client, ask_model, "eastmere-senate", ["Eastmere Senate race winner"], OLD, 1)
  tries = [first] + [replay(ask_model, first, OLD, "original", n) for n in (2, 3)]
  tries += [replay(ask_model, first, NEW, "clarified", n) for n in (1, 2, 3)]
  for t in tries: save("my-attempts.jsonl", t)       # a new file, not the sample

Then label the evidence in my-items.json and run: python3 audit.py my-items.json my-attempts.jsonl
`replay` never contacts Jevlin, so it works with text saved from any search tool.
"""
import json


def as_text(pages):
    """The evidence as text, exactly as the model will read it. Change it to match your agent."""
    return "\n".join(f"[r{n}] {p.url} | {p.title}" for n, p in enumerate(pages, 1))


def parse(reply):
    """The JSON in the model's reply, or None. The reply itself is saved too, so nothing is lost."""
    if not isinstance(reply, str):
        return None
    try:
        return json.loads(reply[reply.index("{"):reply.rindex("}") + 1])
    except ValueError:
        return None


def save(path, attempt):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(attempt, ensure_ascii=False) + "\n")


def record(client, ask_model, question_id, queries, prompt, attempt):
    ids = {"question_id": question_id, "group_id": "original",
           "rollout_id": f"{question_id}.original.{attempt}"}

    # Jevlin keeps each search under the attempt's ids.
    pages = []
    for query in queries:
        pages += client.search(query, rollout=ids, view="merged").merged

    # Jevlin sees none of this. Save it yourself, exactly as sent and received.
    evidence = as_text(pages)       # results numbered once, across all the searches
    reply = ask_model(prompt, evidence)
    return {**ids, "prompt": prompt, "evidence": evidence,
            "reply": reply, "answer": parse(reply)}


def replay(ask_model, recorded, prompt, group, attempt):
    """The same evidence with any prompt. Nothing is searched again."""
    question_id, evidence = recorded["question_id"], recorded["evidence"]
    reply = ask_model(prompt, evidence)
    return {"question_id": question_id, "group_id": group,
            "rollout_id": f"{question_id}.{group}.{attempt}",
            "prompt": prompt, "evidence": evidence, "reply": reply, "answer": parse(reply)}


def send_outcome(client, attempt, label, reward):
    """Attach the answer, what it was scored against, and the reward."""
    ids = {k: attempt[k] for k in ("question_id", "group_id", "rollout_id")}
    return client.rollouts.put_outcome(
        **ids, answer=attempt["answer"], outcome=label, reward=reward)


def read_back(client, question_id):
    """Every attempt at a question: its id, answer, reward and searches. A replay has no searches."""
    cursor = None
    while True:
        page = client.rollouts.export(question_id=question_id, cursor=cursor)
        for line in page.lines:
            yield line["rollout_id"], line["answer"], line["reward"], [s["query"] for s in line["steps"] if s["kind"] == "search"]
        cursor = page.next_cursor
        if not cursor:
            return
