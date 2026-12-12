# Dated search

A dated search returns the web as it was saved at or before a cutoff, and a dated read returns a page as it was saved by then. Use them to evaluate or train an agent on questions whose answers came later: what the agent reads cannot hold the answer. The client checks every dated answer itself, so a page from after the cutoff never reaches you, or a model, as a result.

```python
import datetime as dt
from jevlin import Client

client = Client()
cutoff = dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)
result = client.search("example query", as_of=cutoff, view="merged")
print(result.as_of, result.filters_applied)
read = client.fetch([page.source_id or page.url for page in result.merged[:1]], as_of=cutoff)
```

## The cutoff check

`as_of` is an aware `datetime` or an RFC 3339 string with `Z` or an offset, in whole seconds; a naive datetime or a fractional second is a `ValueError`.

Every call with an `as_of` is checked by a `DatedGuard`: the request is refused before it is sent unless it is at the cutoff and holds only fields this package builds, and a response is refused (`SnapshotGuardError`) if it was served at another cutoff or holds a result published after the cutoff's UTC day. A `published` is compared by its UTC day, read the same way on every supported Python version. A bare date is that day; it may be written `YYYY-MM-DD`, `YYYYMMDD`, `YYYY/MM/DD`, as an ISO week date (`YYYY-Www-D` or `YYYYWwwD`), as an ISO week alone (`YYYY-Www` or `YYYYWww`, which counts as the week's last day) or as an ordinal date (`YYYY-DDD`). A timestamp in the package's one timestamp format (`YYYY-MM-DD`, then `T`, `t` or a space, then a time and an optional zone) is the UTC day of its instant, read as UTC when it has no zone (so `2026-03-05T10:00:00` is refused under a 1 March cutoff). Any other text that starts with a date in one of those forms counts as that day when the rest is a time on that day at UTC or east of it, and as the next day otherwise. It is refused, whatever the date, when the date is followed directly by another digit (such as `2026-0315`), or by a time or an offset with a field out of range, whatever follows it: an hour above 23 other than `24:00`, minutes above 59, seconds above 60, an offset's hours above 23 or minutes or seconds above 59, or a character outside ASCII in place of a digit right after `T`, a colon, a sign or a decimal point (such as `T48:00`, `-24:01`, `T48:00EST` or `T４８:00`). A character outside ASCII right after the date, as in `2026-03-01（日）`, or right after a time's last field, as in `10:30（月）`, is not read as a digit. A week followed by a digit for its day (`YYYY-Www-D`, `YYYYWwwD`) is always read as that week date, never as the week alone followed by other text. Text that does not start with a date is not compared by day. The tool layer's page filter goes further: a timed value it cannot read is left out on every day (see "The cutoff instant" in [Tools for agents and RL](tools.md)).

## Dated reads

`client.fetch(pages, as_of=...)` reads each page as it was saved at or before the cutoff. A dated read is refused like a search: served at another cutoff, or with a page whose `published` is after the cutoff's UTC day (by the same rules).

## Date evidence and undated results

A citation's and a merged page's `date_evidence` is what the service says about the result's date against the cutoff's UTC day: a `DateEvidence`, `PUBLISHED_BEFORE` (`"published_before"`), `SAME_DAY` (`"same_day"`) or `UNDATED` (`"undated"`). It is `None` when the service sent none, and never inferred from `published`. A value this package does not know is an `UnexpectedResponse`.

The guard holds the evidence to the date beside it, and refuses a contradiction (`SnapshotGuardError`). On a merged page, `published_before` needs a `published` on a day before the cutoff's UTC day; `same_day` needs one on the cutoff's UTC day; and `undated` needs no `published` at all. A `published` that the result types read as a date ([What a search returns](search.md#what-a-search-returns)) is on its UTC day. Other text that starts with a date, after surrounding white space is stripped, is judged on the days the cutoff check reads ([The cutoff check](#the-cutoff-check)), failing closed: it is before the cutoff's UTC day only when the latest day it can be on is, and on that day only when both the earliest and the latest day it can be on are. So `same_day` passes there only for a date alone, or for a `YYYY-MM-DD` date with an `HH:MM` time or longer and a zone, such as `2026-03-01T10:00Z`; any other text after a date may be on the day before. Text that does not start with a date agrees with neither. An engine's own citation is refused only for a certain contradiction: `undated` beside a `published` read as a date, or `same_day` beside one on another day.

`undated="drop"` asks the service to leave out the results it cannot date (`"keep"` asks it to keep them). With `drop`, an answer that still holds a result marked `undated` is refused. Either needs a dated call; without one it is a `ValueError`.

A dated search's `result.filters_applied` is an `AsOfCounts`: the `cutoff` the check ran at, its `source` (`"key"` when a pinned run key supplied it), and the counts the service reports (`dropped`, `dropped_undated`, `published_before`, `same_day`, `undated`), each `None` when not sent.

## Saved copies, evidence and `use`

A read page carries what the service knows about the copy it returned, and each field is `None` when the service did not send it: `saved_at` (when the copy was saved), `saved_basis` and `saved_precision` (how that time was found, and how exact it is), `copy_ref`, `published`, `date_evidence`, `attribution` (a read-only, hashable mapping with the licence and links to keep when you reuse the text) and, on a page that failed, `tried`, a tuple of `(provider, outcome)`. A search citation has `saved_at`. `provider`, `reason`, `saved_basis`, `saved_precision` and the outcomes in `tried` are open sets: a value this package has not seen is passed through as sent, never an error.

`use=` on `search` and `fetch` says what an answer is for: `"training"`, `"evaluation"` or `"serving"`. It needs a dated call (`as_of`, a guard or `pinned_as_of`), is sent only when you give it, and any other value is a `ValueError` before anything is sent. A service that does not accept the field yet refuses it, so leave it out against one. When you send it, the answer must say it was served for the same use (`result.use`); an answer that says another use, or none, is refused with a `SnapshotGuardError`.

A dated answer is also refused when a copy was saved after the cutoff. `saved_at` is compared as an instant; a copy saved to the day (`saved_precision` of `"day"`) counts only when the end of its own calendar day, in the offset it was written in, is at or before the cutoff, so a copy saved on the cutoff's own day is refused; any other known precision (second, hour or none) is compared as an instant. `saved_precision` is read without regard to ASCII case, and a precision this package does not know is treated as a day. A `saved_at` that cannot be read is refused, and so is a missing one when the copy's basis (`capture`, `revision`, `filing` or `version`) says it has one. On a search, a citation's copy is judged by its candidate's `saved_basis` and `saved_precision`, and a merged page's by its own.

## Which providers may answer: `DatedGuard`

Which providers may answer stays your choice: pass `DatedGuard(as_of, allowed_providers=..., read_providers=...)` and list the names you accept. Without the sets, a provider this package has not seen is accepted.

```python
from jevlin import Client, DatedGuard

client = Client()
guard = DatedGuard("2026-03-01T00:00:00Z", allowed_providers={"provider-a", "provider-b"}, read_providers={"provider-a"})
result = client.search("example query", guard=guard)  # dated at the guard's cutoff
```

`allowed_providers` is checked against each candidate's `provider` and against the providers the answer says ran; `read_providers` against the `provider` of each page read `ok`. A call with a guard and no `as_of` is dated at the guard's cutoff; with both, an `as_of` that is not the guard's cutoff is refused before anything is sent (`SnapshotGuardError`). A guard is read-only once built. It can be copied (`copy.copy` and `copy.deepcopy` return the same object) and pickled; an unpickled guard is rebuilt through the constructor. `pinned=True` is for a client whose key carries the cutoff: see [Run keys](run-keys.md).
