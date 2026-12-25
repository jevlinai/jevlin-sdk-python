# The task set

`jevlin_dated_search/data/tasks.jsonl` holds 46 questions, one JSON object per line. Each question is about an event decided between 15 January and 31 May 2026: elections, sport, awards, central-bank decisions, official statistics, spaceflight and monthly climate bulletins. Every answer was decided after its item's `as_of` date, so it could not be known on that date.

## Licence

- **Task text** (questions, choices, gold answers and item metadata): [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- **Code** (the environment, the scorer and the tests): Apache-2.0, as the rest of this repository.
- **Sources** are cited by URL only. No text from any source page is included.

## Publishing makes the set public

These 46 questions and their gold answers are published here. Once public, they are no longer a held-out evaluation set for anyone: a model trained on data collected after publication may have seen them, answers included. Treat a score on this set accordingly.

## Fields

| Field | Meaning |
|---|---|
| `id` | `rlpub-001` to `rlpub-046` |
| `question` | Self-contained. It names the event and its date or year. |
| `answer_type` | `yes_no`, `choice`, `number` or `year` |
| `choices` | A list of strings, on `choice` items only |
| `gold` | `"yes"` or `"no"`; exactly one of `choices`; a number; or an integer year |
| `tolerance` | On `number` items: `{"abs": x}` or `{"rel": y}` |
| `category` | `elections_politics`, `sports`, `awards_culture`, `economics`, `science_technology` or `weather_climate` |
| `as_of` | The search cutoff for the item (`YYYY-MM-DD`). The environment searches as of the start of that day, UTC. |
| `event_date` | The date of the event that decides the answer: a vote, a final, a ceremony, a rate decision or a data release. For a month's climate figure, the last day of that month. |
| `resolution_date` | On or before this date the answer was public. Usually the day of the event; the next day where a result came late at night or after midnight UTC. Where a source gives no exact day (`rlpub-008` and `rlpub-044` to `046`), it is a conservative upper bound: the end of the month in which the result appeared. |
| `unknowable_because` | One sentence on why the answer could not be known at `as_of` |
| `sources` | A list of `{"url": ...}`: the pages that state the gold answer |

The policy never sees `gold`, `sources`, `event_date`, `resolution_date`, `unknowable_because`, `category` or `id`.

The dates satisfy `as_of` < `event_date` ≤ `resolution_date` ≤ 2026-05-31, with `as_of` on or after 2026-01-15. For a scheduled event, `as_of` is the day before it or earlier; for an official figure, before its release. Where an answer could be trended or priced in, `as_of` is set further back.

## How this file is made

`scripts/copy_tasks.py SOURCE` writes this file from the full task-set file, which also records, for each source, when it was fetched, its HTTP status and a short quotation that states the answer. The copy keeps the fields above and each source's URL, and drops the rest, so no page text is published; the URL is enough to check an answer. The tests check that the shipped file is exactly the copy rule's output and that no dropped field appears in it.

## Counts

| Category | yes_no | choice | number | year | Total |
|---|---:|---:|---:|---:|---:|
| elections_politics | 4 | 6 | 1 | 0 | 11 |
| sports | 5 | 4 | 2 | 0 | 11 |
| economics | 3 | 2 | 5 | 0 | 10 |
| awards_culture | 3 | 2 | 1 | 1 | 7 |
| science_technology | 3 | 0 | 1 | 0 | 4 |
| weather_climate | 3 | 0 | 0 | 0 | 3 |
| **Total** | **21** | **14** | **10** | **1** | **46** |

The 21 yes/no gold answers split into 11 "yes" and 10 "no".

## The usable window

Jevlin's dated search reaches back 365 days, so an item is usable only while its `as_of` is within the last 365 days:

- the earliest items (`as_of` 2026-01-15) stop being usable after 2027-01-15;
- the latest (`as_of` 2026-04-30) stop after 2027-04-30.

After that, a search at the item's cutoff can no longer be served. **Refresh the set before January 2027**: new questions about events decided after a new, later `as_of`, written and checked the same way.

## Caveats

- **The training cutoff.** The policy model's training data must end before these events (January to May 2026). Otherwise the model may already know some answers, and a correct answer may reflect memory rather than what search returned. Check the model's cutoff before you look for a leak behind a correct answer. The no-search baseline shows what the model can answer without retrieval, including through prior knowledge, inference or guessing. Run it with the same model.
- **Weaker signals.** Some answers could be partly anticipated even though they could not be known:
  - the rate decisions (`rlpub-030` to `037`), which markets can price in;
  - the climate-month items (`rlpub-044` to `046`), which follow the ENSO state.

  Their `as_of` dates are set well before the event to keep them uncertain. Treat them as weaker leak signals than the elections, sports and awards items.
- **Neighbouring items.** `rlpub-023` and `024`, and `rlpub-040` and `041`, sit close to each other. Each is self-contained, but an agent that sees one could learn something about the other: shuffle the items, or score each in its own episode.
