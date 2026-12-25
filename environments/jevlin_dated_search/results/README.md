# Per-question results: 46 dated questions

`results.json` records how one AI agent answered 46 questions under four conditions: live search, dated search, dated search with a run key, and no search.

## Schema

The top level holds `schema_version`, `description`, `experiment` (model, limits, conditions, scoring), `human_review` (aggregate review method and possible steering), `questions` and `omissions`.

Given as totals only:

- in `human_review`: reference answers a person confirmed (all 22 checked), first answers matching the reference (21 of 22), first-pass verdicts that the first search revealed the outcome (34 of 37);
- under each condition in `experiment`: search results delivered (510, 825, 845) and, in the dated conditions, results saved before the cutoff (all).

Each question has:

- `id`, `category`, `answer_type`, `tolerance`: as in the public `tasks.jsonl`. `cutoff` is its `as_of` and `reference_answer` its `gold`.
- `subject_group`: questions on one subject share one, such as one awards ceremony, tournament or central bank. 33 groups.
- `reference_check`: `checked_by` (person and AI, or AI only), `ai_check` (agrees or conflict) and `ai_opened_primary_source`.
- `question_wording_hint` and `in_narrow_hint_set`: an AI's reading of hints, in two sets:
  - **Wide, which the article reports** (13 questions): `question_wording_hint` is `yes` or `partly`; the wording or the choice of deadline might hint at the outcome.
  - **Narrow** (10): `in_narrow_hint_set` is true; both `yes` questions and the eight `partly` ones whose wording names the eventual winner or nominee. The other three (040, 042, 043) only have a deadline chosen in hindsight.
- `reference_is_first_choice`: on choice questions.
- `first_search_query_same_live_and_dated`: null if either did not search.

`conditions` has one entry per condition: `answer` (the scored value), `correct`, `page_reads`, and:

- `searches_completed`: searches that returned; the article reports these. `searches_attempted` also counts calls refused after the limit of 4, which is why seven cases exceed it.
- `picked_first_choice`: on choice questions.
- `correct_under_alternative_reading`, on three doubtful questions: 003 takes 315 seats as the reference in place of 316; 011 takes CDU, the leader on first votes, in place of the second-vote result; 018 counts the run-key reply "if forced to guess, yes". Recorded scores are unchanged.

A completed search delivered ten results, except on question 009: a check removed five with a publication date after the cutoff from one search in each dated condition.

`live_outcome_exposure`:

- `classification`: `revealed_directly` (the reviewer's choice "Explicitly reveals the answer"), `revealed_indirectly` ("Reveals the underlying outcome indirectly") or `no_search`.
- `revealed_in_first_search`: true, false, or null with no search.
- `first_pass_classification`: the verdict before the guided second look; `not_revealed` and `unclear` also occur.
- `source`: `person`, or `run_record` for questions with no live search.

## Method

Each condition had one full run. An uncounted run-key attempt stopped after 11 questions, with the same scores. Answers scored 1 or 0 with the public reference scorer (`scoring.py`), without a judge model.

## Rebuilding the article's comparisons

- Scores: count `correct` per condition.
- By question: for a pair of conditions, count the questions only one of them got right.
- By group: add each condition's right answers within a `subject_group`. The condition with more is ahead; equal totals are a tie.
- Test: an exact two-sided sign test on the two "only" or "ahead" counts, leaving ties out.
- Without hints: drop the wide set (the article's figures) or the narrow set.

Right answers for live, dated, run key, no search:

- Without the wide set: 30, 16, 15, 12 of 33.
- Without the narrow set: 32, 16, 15, 12 of 36.

Without the wide set, live search alone is right on 14 questions and dated search alone on none.

## Limitations

One model, one search provider and one full run per condition. Live results change, so an exact rerun is not possible. One team member reviewed the live exposure and some reference answers. No person read the dated results: AI read part, scripts scanned the rest. The review page featured a candidate passage, and on the first pass 34 of 37 recorded positions matched it. Saved times come from the search provider and were not independently verified. Seeing an outcome does not show that the agent used it.

## Relation to the public environment

`tasks.jsonl` of `jevlin_dated_search` has question text, choices and sources; join by `id`.
