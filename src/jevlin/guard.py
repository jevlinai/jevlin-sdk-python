"""The cutoff guard: refuses a dated request that is not at the cutoff, and a response that is not.

`check_request` runs before every attempt, `check_response` on every 200. A violation raises
SnapshotGuardError; the messages are fixed texts and never hold a key, a header, a body or a server string.
"""
import datetime as dt
import re
from collections.abc import Callable, Iterable, Mapping
from typing import NamedTuple, NoReturn

from .errors import SnapshotGuardError
from .evidence import DateEvidence, lookup_date_evidence
from .timeutil import (
    OVER_PRECISE_US,
    US_PER_DAY,
    date_only,
    dates_at_start,
    parse_cutoff,
    parse_echo,
    parse_instant,
    parse_published,
    parse_saved_at,
    read_stamp,
    utc_day,
)

SEARCH_PATH = "/v1/search"
FETCH_PATH = "/v1/fetch"

# the fields this package builds itself (not every field the API accepts)
SEARCH_FIELDS = frozenset({"query", "as_of", "undated", "tier", "providers", "max_results", "rollout", "view", "use"})
FETCH_FIELDS = frozenset({"pages", "as_of", "max_chars", "offset", "rollout", "use"})
_ALLOWED = {SEARCH_PATH: SEARCH_FIELDS, FETCH_PATH: FETCH_FIELDS}

# a copy basis that promises a `saved_at`: a page, citation or merged entry on one of these without it is refused
_PROMISED_BASES = frozenset({"capture", "revision", "filing", "version"})


def _refuse(message: str) -> SnapshotGuardError:
    return SnapshotGuardError(message)


# A tail that may follow a date, in text the timestamp pattern cannot read, without moving the value past that date
# in UTC:
# - T, t or a space;
# - an hour from 00 to 23, then optionally minutes (00-59) and seconds (00-60: a leap second is the last second of
#   its own UTC day), with or without colons, the last of them optionally with a fraction;
# - then no zone (taken as UTC), Z, z, UTC or GMT, or a + offset (east of UTC, so its UTC time is earlier), each
#   optionally after a space.
# Each time it allows is before 24:00 at UTC.
_TIME_ON_THE_DAY = re.compile(
    r"[Tt ](?:[01][0-9]|2[0-3])(?::?[0-5][0-9](?::?(?:[0-5][0-9]|60))?)?(?:[.,][0-9]*)?"
    r"(?:[Zz]| ?UTC| ?GMT| ?\+[0-9:.,]*)?"
)

# What counts as a digit in a time after a date: an ASCII digit or any character outside ASCII, as in the tool layer's
# filter, written as one class (no ASCII character but a digit). Not `\d`, whose set grows with each Unicode version
# Python ships. A field holding a character outside ASCII is out of range.
_DIGIT_LIKE = r"[^\x00-\x2f\x3a-\x7f]"
# A field of a time: two `_DIGIT_LIKE` right after T, a colon or a sign, and two ASCII digits otherwise. Minutes and
# seconds written without a colon are ASCII only, so text glued to a time, as in `10:30（月）`, is not read as its
# seconds. A fraction, after its decimal point, is read in `_DIGIT_LIKE`.
_FIELD = "(?:(?<=[Tt:+-])" + _DIGIT_LIKE * 2 + "|[0-9]{2})"
# A time after a date, in the shapes the day check reads as one (`_TIME_ON_THE_DAY` above, `timeutil._STAMP`), with
# any digits (`_FIELD`, written F below; `_DIGIT_LIKE` in a fraction, written #) in each field, so that a field out of
# range is found whatever follows the time:
# - T or t and an hour, then optionally minutes and seconds, with or without colons; or a space and hh:mm with an
#   ASCII hour, then optionally seconds (after a space, a bare number may be a year or a count, not a time);
# - then optionally a fraction, and a zone: Z, z, UTC, GMT, or a sign and an offset (hh, hh:mm or hhmm, optionally
#   with seconds and a fraction), each but Z optionally after a space.
_TIME_SHAPED = re.compile(
    (
        r"(?:[Tt]|(?= [0-9]{2}:) )(?P<hour>F)(?::?(?P<minute>F)(?::?(?P<second>F))?)?(?:[.,](?P<fraction>#*))?"
        r"(?:[Zz]| ?UTC| ?GMT| ?[+-](?P<off_h>F)(?::?(?P<off_m>F)(?::?(?P<off_s>F))?)?(?:[.,](?P<off_f>#*))?)?"
    )
    .replace("F", _FIELD)
    .replace("#", _DIGIT_LIKE)
)
_TIME_FIELDS = ("hour", "minute", "second", "fraction", "off_h", "off_m", "off_s", "off_f")
_ASCII_DIGIT = re.compile(r"[0-9]")


class _DayRead(NamedTuple):
    """What `_day_read` finds in a `published` text, as proleptic Gregorian ordinals, which may lie outside what `date`
    covers. Each comes out the same on every Python version."""

    named: int  # the day the text names
    earliest: int  # a lower bound: never after the value's actual UTC day
    latest: int  # an upper bound: never before the value's actual UTC day


def _day_read(raw: object) -> _DayRead | None:
    """For a `published` text: the day it names, and the earliest and the last UTC day it can be on; or None when no
    date starts it. After surrounding white space is stripped:
    - a date-only value (`timeutil.date_only`, with one trailing Z or z allowed): its day, three times;
    - a value `timeutil.read_stamp` reads: the day written, and the UTC day of its instant, taken 2 microseconds
      earlier for the earliest and 2 later for the last when a fraction had to be shortened. With no zone the instant
      is read as UTC, and the earliest is the day before the day written, since it may have been written east of UTC;
    - any other text: each date form that starts it (`timeutil.dates_at_start`) is one reading, with its day D. The
      reading's last day is D when the rest of the text is a time on that day (`_TIME_ON_THE_DAY`), and D + 1
      otherwise: a time up to 24:00 in any zone, west of UTC included, is on D + 1 at the latest (text with a time
      or an offset out of range, or a date followed by more digits, is refused: `_out_of_range`). Its earliest is
      D - 1 when anything follows the date, since a time east of UTC may be on D - 1, and D otherwise. When two forms
      both start the text, the day it names is that of the longest one, the earliest is the earliest any reading
      gives, and the last UTC day is the latest any reading gives."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    day = date_only(text[:-1] if text[-1:] in ("Z", "z") else text)
    if day is not None:
        return _DayRead(day.toordinal(), day.toordinal(), day.toordinal())
    stamp = read_stamp(text)
    if stamp is not None:
        instant = stamp.instant()
        slack = OVER_PRECISE_US if stamp.over_precise else 0
        written = stamp.date.toordinal()
        earliest = written - 1 if stamp.offset_us is None else (instant - slack) // US_PER_DAY + 1
        return _DayRead(written, earliest, (instant + slack) // US_PER_DAY + 1)
    found = dates_at_start(text)
    if not found:
        return None
    named = max(found, key=lambda reading: reading[1])[0].toordinal()
    earliest = min(start.toordinal() - (1 if end < len(text) else 0) for start, end in found)
    last = max(start.toordinal() + (0 if _TIME_ON_THE_DAY.fullmatch(text, end) else 1) for start, end in found)
    return _DayRead(named, earliest, last)


def _out_of_range(raw: object) -> bool:
    """True for a `published` text where `_day_read`'s bound of D + 1 does not hold: a date followed by a time or an
    offset with a field out of range, or by more digits. Such text is refused (`DatedGuard.check_response`).

    After surrounding white space is stripped, text that `parse_published`, `timeutil.date_only` (with one trailing Z
    or z) or `timeutil.read_stamp` reads is never out of range. For other text, each date form that starts it
    (`timeutil.dates_at_start`) is out of range when:
    - an ASCII digit follows it directly: the form ended inside a longer number, so `2026-0315` may be 15 March rather
      than 31 January followed by a 5. A week date's day digit is part of its form (`timeutil._DATE_FORMS`);
    - a time follows it (`_TIME_SHAPED`, whatever follows the time) with a field that holds a character outside
      ASCII, or whose hour is above 23 (except 24:00, with zero minutes, seconds and fraction, which is the next day's
      start), whose minutes are above 59 or seconds above 60 (a leap second), or whose offset has hours above 23, or
      minutes or seconds above 59.
    Text with no date at its start is never out of range."""
    if not isinstance(raw, str):
        return False
    text = raw.strip()
    if not any(_runs_out_of_range(text, end) for _, end in dates_at_start(text)):
        return False
    # checked last: on a long text, reading it with the grammar is the slow part
    unread = parse_published(raw) is None and read_stamp(text) is None
    return unread and date_only(text[:-1] if text[-1:] in ("Z", "z") else text) is None


def _runs_out_of_range(text: str, end: int) -> bool:
    """`_out_of_range` for the date form that ends at `end`: a digit or an out-of-range time follows it."""
    if _ASCII_DIGIT.match(text, end) is not None:
        return True
    time = _TIME_SHAPED.match(text, end)
    return time is not None and _fields_out_of_range(time)


def _fields_out_of_range(time: re.Match[str]) -> bool:
    if not all((time[name] or "").isascii() for name in _TIME_FIELDS):
        return True
    hour, minute, second = int(time["hour"]), int(time["minute"] or 0), int(time["second"] or 0)
    fraction: str = time["fraction"] or ""
    start_of_next_day = hour == 24 and minute == 0 and second == 0 and fraction.strip("0") == ""
    off_hours, off_minutes, off_seconds = int(time["off_h"] or 0), int(time["off_m"] or 0), int(time["off_s"] or 0)
    return (
        (hour > 23 and not start_of_next_day)
        or minute > 59
        or second > 60
        or off_hours > 23
        or off_minutes > 59
        or off_seconds > 59
    )


def _published_texts(path: str, body: Mapping[str, object]) -> list[object]:
    """Each `published` the day check reads in a response: a search's citations and merged entries, or a read's
    pages."""
    groups: list[object] = []
    if path == FETCH_PATH:
        groups.append(body.get("pages"))
    else:
        candidates = body.get("candidates")
        if isinstance(candidates, list):
            groups.extend(cand.get("citations") for cand in candidates if isinstance(cand, dict))
        groups.append(body.get("merged"))
    return [
        item.get("published") for group in groups if isinstance(group, list) for item in group if isinstance(item, dict)
    ]


def _rebuild_guard(
    as_of: dt.datetime,
    pinned: bool,
    allowed_providers: tuple[str, ...] | None,
    read_providers: tuple[str, ...] | None,
) -> "DatedGuard":
    return DatedGuard(as_of, pinned=pinned, allowed_providers=allowed_providers, read_providers=read_providers)


class DatedGuard:
    """`as_of` is the cutoff (an aware datetime, or an RFC 3339 string with Z or an offset), held as UTC.

    `pinned=True` lets a request omit `as_of` (the key itself carries the cutoff); a request that has one must
    still equal the cutoff. `allowed_providers` and `read_providers` (default: not checked) limit which
    providers may have answered a search or read a page. Both are opt-in, because the set of providers grows: a
    name this package has not seen is accepted unless you list the ones you accept, for example
    `read_providers={"provider-a", "provider-b"}`.

    A copy that was saved after the cutoff is refused whatever the provider: its `saved_at` must not be after the
    cutoff (a copy saved to the day must have its whole day before the cutoff), must be readable when present
    (RFC 3339 with T or t, seconds with at most six fraction digits, and Z, z or an offset), and must be present when
    the copy's basis is capture, revision, filing or version.

    A guard is read-only once built: assigning or deleting any attribute is an AttributeError, and calling
    `__init__` again is a TypeError, so the cutoff and the UTC day the checks compare against are always derived
    from the same value.
    """

    __slots__ = ("_cutoff", "_pinned", "_day", "_allowed", "_read")
    _cutoff: dt.datetime
    _pinned: bool
    _day: dt.date
    _allowed: frozenset[str] | None
    _read: frozenset[str] | None

    def __init__(
        self,
        as_of: dt.datetime | str,
        *,
        pinned: bool = False,
        allowed_providers: Iterable[str] | None = None,
        read_providers: Iterable[str] | None = None,
    ) -> None:
        if hasattr(self, "_cutoff"):  # __init__ called again on a built guard: it would move the cutoff
            raise TypeError("a DatedGuard is initialized once")
        cutoff = parse_cutoff(as_of)
        init = object.__setattr__  # the one way in: __setattr__ below refuses every assignment
        init(self, "_cutoff", cutoff)
        init(self, "_pinned", bool(pinned))
        init(self, "_day", utc_day(cutoff))
        init(self, "_allowed", None if allowed_providers is None else frozenset(allowed_providers))
        init(self, "_read", None if read_providers is None else frozenset(read_providers))

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError("a DatedGuard is read-only")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError("a DatedGuard is read-only")

    @property
    def cutoff(self) -> dt.datetime:
        return self._cutoff

    @property
    def pinned(self) -> bool:
        return self._pinned

    def __copy__(self) -> "DatedGuard":
        return self  # read-only once built, so a copy may be the same object

    def __deepcopy__(self, memo: dict[int, object]) -> "DatedGuard":
        return self

    def __reduce__(self) -> tuple[Callable[..., "DatedGuard"], tuple[object, ...]]:
        # rebuilt through the constructor on loads, so every check in __init__ runs again; the day is derived
        allowed = None if self._allowed is None else tuple(sorted(self._allowed))
        read = None if self._read is None else tuple(sorted(self._read))
        return (_rebuild_guard, (self._cutoff, self._pinned, allowed, read))

    def __repr__(self) -> str:
        return f"DatedGuard(as_of={self.cutoff.isoformat()}, pinned={self.pinned})"

    # ------------------------------------------------------------------ requests

    def check_request(self, method: str, path: str, body: Mapping[str, object] | None) -> None:
        if method != "POST" or path not in _ALLOWED:
            raise _refuse("refused: not one of the two dated routes")
        if not isinstance(body, Mapping):
            raise _refuse("refused: a dated request has a JSON object body")
        if "as_of" in body:
            if parse_instant(body["as_of"]) != self.cutoff:
                raise _refuse("refused: as_of is not the cutoff")
        elif not self.pinned:
            raise _refuse("refused: a dated request without as_of")
        if any(k not in _ALLOWED[path] for k in body):
            raise _refuse("refused: the request has a field this package does not build")
        if "undated" in body:
            undated = body["undated"]
            if not (isinstance(undated, str) and undated in ("keep", "drop")):
                raise _refuse("refused: undated is keep or drop")

    # ------------------------------------------------------------------ responses

    def check_response(self, path: str, body: Mapping[str, object], request_body: Mapping[str, object]) -> None:
        """A search sent without `as_of` (a pinned run key's call) must also say `filters_applied.as_of.source`
        is `"key"`: the key's cutoff was applied. A read has no `filters_applied`; its top-level
        `as_of` echo is its check, as for every read."""
        if path not in _ALLOWED:
            raise _refuse("refused: not one of the two dated routes")
        if parse_echo(body.get("as_of")) != self.cutoff:  # whole seconds: .000000001Z is not the cutoff
            raise _refuse("stopped: the response was not served at the cutoff")
        if "use" in request_body:  # the use the caller declared must be the one the answer says it was served for
            echoed = body.get("use")
            if not isinstance(echoed, str) or echoed != request_body["use"]:
                raise _refuse("stopped: the response was served for another use")
        if path == SEARCH_PATH:
            self._check_search(body, request_body.get("undated") == "drop", "as_of" not in request_body)
        else:
            self._check_fetch(body)
        # last, so that a response refused for another reason keeps that reason
        if any(_out_of_range(raw) for raw in _published_texts(path, body)):
            raise _refuse("stopped: a result's published text holds a date with a time, offset or digits out of range")

    def _check_search(self, body: Mapping[str, object], drop_undated: bool, key_cutoff: bool) -> None:
        filters = body.get("filters_applied")
        counts = filters.get("as_of") if isinstance(filters, dict) else None
        if not isinstance(counts, dict) or parse_echo(counts.get("cutoff")) != self.cutoff:
            raise _refuse("stopped: filters_applied.as_of does not name the cutoff")
        if key_cutoff and counts.get("source") != "key":
            raise _refuse("stopped: a search sent without as_of was not served at the key's cutoff (source is not key)")
        decision = body.get("decision")
        if self._allowed is not None and isinstance(decision, dict) and "providers" in decision:
            if not self._providers_within(decision["providers"], self._allowed):
                raise _refuse("stopped: the search was routed to a provider that is not allowed")
        candidates = body.get("candidates")
        if not isinstance(candidates, list):
            raise _refuse("stopped: the response has no readable candidates")
        for cand in candidates:
            if not isinstance(cand, dict):
                raise _refuse("stopped: a candidate is not an object")
            if self._allowed is not None:
                provider = cand.get("provider")
                if not isinstance(provider, str) or provider not in self._allowed:
                    raise _refuse("stopped: a provider that is not allowed answered")
            basis, precision = cand.get("saved_basis"), cand.get("saved_precision")
            citations = cand.get("citations")
            if citations is None:
                continue
            if not isinstance(citations, list):
                raise _refuse("stopped: citations is not a list")
            for cit in citations:
                self._check_entry(cit, merged=False, drop_undated=drop_undated)
                if isinstance(cit, dict):
                    self._check_saved(cit, basis, precision)
        merged = body.get("merged")
        if merged is not None:
            if not isinstance(merged, list):
                raise _refuse("stopped: merged is not a list")
            for entry in merged:
                self._check_entry(entry, merged=True, drop_undated=drop_undated)
                if isinstance(entry, dict):
                    # a merged entry's own basis and precision, as a read page's
                    self._check_saved(entry, entry.get("saved_basis"), entry.get("saved_precision"))

    @staticmethod
    def _providers_within(value: object, allowed: frozenset[str]) -> bool:
        return isinstance(value, list) and all(isinstance(p, str) and p in allowed for p in value)

    def _check_fetch(self, body: Mapping[str, object]) -> None:
        pages = body.get("pages")
        if not isinstance(pages, list):
            raise _refuse("stopped: the response has no readable pages")
        for page in pages:
            if not isinstance(page, dict):
                raise _refuse("stopped: a page is not an object")
            # a page that carries a published date is checked as a citation is
            self._published_day(page.get("published"))
            if page.get("status") == "ok":
                self._check_saved(page, page.get("saved_basis"), page.get("saved_precision"))
            if self._read is not None and page.get("status") == "ok":
                provider = page.get("provider")
                if not isinstance(provider, str) or provider not in self._read:
                    raise _refuse("stopped: a page was read from a provider that is not allowed")

    def _check_saved(self, entry: Mapping[str, object], basis: object, precision: object) -> None:
        """The `saved_at` of a copy: readable, and not after the cutoff. `precision` is folded in ASCII only. At
        "second", "hour", "none" or no precision it is compared to the second, and equal to the cutoff is kept. At
        "day", or any precision not known here, the end of the value's own calendar day (in its own offset) must be
        at or before the cutoff. Absent is refused only when `basis` promised one."""
        raw = entry.get("saved_at")
        if raw is None:
            if isinstance(basis, str) and basis in _PROMISED_BASES:
                raise _refuse("stopped: a copy has no saved_at though its basis promises one")
            return
        saved = parse_saved_at(raw)
        if saved is None:
            raise _refuse("stopped: a copy's saved_at cannot be read")
        folded = precision.lower() if isinstance(precision, str) and precision.isascii() else precision
        try:
            if folded is None or folded in ("second", "hour", "none"):
                over = saved
            else:
                # "day", and any precision this package does not know: judged by the whole day, in the value's offset
                over = dt.datetime.combine(saved.date() + dt.timedelta(days=1), dt.time(), tzinfo=saved.tzinfo)
            late = over.astimezone(dt.UTC) > self._cutoff
        except OverflowError:
            late = True
        if late:
            raise _refuse("stopped: a copy was saved after the cutoff")

    def _published_day(self, raw: object) -> dt.date | None:
        """The UTC day of a `published` text, or None if there is none or `parse_published` cannot read it. A day
        after the cutoff's is refused. So is other text whose day read (`_day_read`: never earlier than its UTC day
        could be) is after the cutoff's day: no zone, no seconds, "+0000", a leap second, a time the grammar cannot
        read after a date ..."""
        published = parse_published(raw)
        day = utc_day(published) if published is not None else None
        if day is not None and day > self._day:
            raise _refuse("stopped: a result is published after the cutoff's UTC day")
        if day is None:
            read = _day_read(raw)
            cutoff_day = self._day.toordinal()
            if read is not None and read.latest > cutoff_day:
                if read.named > cutoff_day:
                    raise _refuse("stopped: a result's published text starts with a date after the cutoff's UTC day")
                raise _refuse("stopped: a result's published text may be after the cutoff's UTC day")
        return day

    def _check_entry(self, entry: object, *, merged: bool, drop_undated: bool) -> None:
        if not isinstance(entry, dict):
            raise _refuse("stopped: a result is not an object")
        raw = entry.get("published")
        day = self._published_day(raw)
        evidence = lookup_date_evidence(entry.get("date_evidence"))
        if evidence is None:
            return
        if drop_undated and evidence is DateEvidence.UNDATED:
            raise _refuse("stopped: an undated result came back under undated drop")
        if merged:
            # the page's earliest date: the evidence must agree with it
            read = _day_read(raw) if day is None else None
            if read is not None:
                # text `parse_published` cannot read that starts with a date (a basic or week form, a date and more
                # text ...): judged on its day read, failing closed. Before the cutoff's UTC day only when the last day
                # it can be on is; on that day only when the earliest and the last day it can be on both are.
                cutoff_day = self._day.toordinal()
                before = read.latest < cutoff_day
                same_day = read.earliest == cutoff_day and read.latest == cutoff_day
            else:
                before = day is not None and day < self._day
                same_day = day is not None and day == self._day
            if evidence is DateEvidence.PUBLISHED_BEFORE and not before:
                bad = True
            elif evidence is DateEvidence.SAME_DAY and not same_day:
                bad = True
            elif evidence is DateEvidence.UNDATED and raw is not None:
                bad = True
            else:
                bad = False
        else:
            # a listing's own date is its provider's: refuse only a certain contradiction
            bad = (evidence is DateEvidence.UNDATED and day is not None) or (
                evidence is DateEvidence.SAME_DAY and day is not None and day != self._day
            )
        if bad:
            raise _refuse("stopped: a result's date_evidence contradicts its published date")
