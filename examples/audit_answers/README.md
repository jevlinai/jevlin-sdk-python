# Audit answers your agent already gets right

A small, invented example that checks an agent's saved answers for credits their evidence doesn't support, even when the outcome is right. It goes with the article [Your search agent scored 100%. What did you actually measure?](https://jevlin.ai/blog/right-answer-wrong-attribution/)

```
python3 audit.py                 # score the invented attempts
python3 -m unittest -v           # the tests
```

`audit.py` needs Python 3.9 or later and nothing else. It calls no model and no service. It should print what is in `expected-output.txt`.

| File | What it is |
|---|---|
| `items.json` | Four invented questions: the right outcome, the results, and a label on each result saying who it credits |
| `attempts.jsonl` | 24 invented attempts, two wordings by three attempts. **Written by hand, not by a model**, so that each score has something to catch. They are not findings. |
| `audit.py` | The scorer: outcome, unsupported credits, missed credits, exact credits and citations, apart. Then a word-rule baseline and the questions where attempts earn different rewards. |
| `expected-output.txt` | What `python3 audit.py` prints for the invented attempts |
| `record_with_jevlin.py` | Optional, and the only file that uses Jevlin (needs an API key; a search is billed). Records an attempt through Jevlin, replays its evidence with another wording, sends the outcome, reads it back |
| `test_example.py` | The tests. The Jevlin ones need the client (`pip install jevlin`, 0.3.0 or later, Python 3.11 or later) and talk only to a stand-in on your machine. |

## What it does with awkward input

- The order of the attempts never changes the report.
- Every `group_id` in the file gets a column, even if none of its answers can be read. Unreadable answers are counted for each, and earn no reward.
- A comparison that can't be made says so, and why. A count over nothing prints `n/a`.
- A question with more readable answers under one wording is left out of the comparison, and counted as left out.
- It stops, with the reason, on repeated attempts, different evidence for one question, unlabelled questions, labels that don't match the saved evidence, repeated ids and lines that aren't JSON. Each result must start its own line with its id, as in `[r1]` or `[1]`.
- It can't tell whether your labels are right, or whether two spellings are one name.

## On your own data

1. Set `BASELINE` and `INTERVENTION` at the top of `audit.py` to the `group_id` of the wording you started from and the one you changed to. Set `OUTCOME` and `CREDIT` to the names of those two fields in your agent's answers, for example `finding` and `conducted_by`. In an answer, each credit is an object with a name and the ids of the results it rests on, as in `{"name": "News Network", "results": ["r1"]}`, and an empty list says that the evidence credits nobody. A plain name there makes the whole answer count as one that could not be read. In `items.json`, `outcome` and `credits` keep their names, and `credits` is a list of plain names. Replace `WINNING_WORDS`, which the word rule uses. Start new files and pass them: `python3 audit.py my-items.json my-attempts.jsonl`.
2. Record one attempt per question and replay the rest, so that every attempt saw the same text. The scorer stops if any question's attempts saw different evidence, or if an attempt was saved twice.
3. Number the results once across all of an attempt's searches, so that an id names one result.
4. Label the evidence yourself, before you read the answers.
5. Bring names and outcomes to one form first, or to fixed ids. "AP" and "Associated Press" are one organisation, and the scorer compares exact text.
6. `reward` is one possible choice. Write yours down before you look at the scores.

When you save or export search results, check the retention and usage terms of the underlying providers.

## How it was tested

- **Offline:** the tests, with the published client 0.3.0 and a stand-in for the service on the same machine.
- **Once on Jevlin's beta service**, on 29 December 2026 (UTC): one attempt recorded with two searches ($0.042), five replays with no further search, six outcomes sent, and all six attempts exported with the answers, rewards and searches as sent. A fixed function took the model's place.
- **Not on the live service, and not with a real model.**

## Licence

The files of this example are Jevlin's own work, the invented questions, results and answers included. They are under the Apache License 2.0, as is the rest of this repository.

The licence covers these files only. It doesn't cover search results that you record or export: those stay under their own terms.
