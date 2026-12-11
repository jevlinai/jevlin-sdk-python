"""The cutoff guard: refuses a dated request that is not at the cutoff, and a response that is not.

`check_request` runs before every attempt, `check_response` on every 200. A violation raises
SnapshotGuardError; the messages are fixed texts and never hold a key, a header, a body or a server string.
"""
import datetime as dt
from collections.abc import Iterable, Mapping
from typing import NoReturn

from .errors import SnapshotGuardError
from .evidence import DateEvidence, lookup_date_evidence
from .timeutil import parse_cutoff, parse_echo, parse_instant, parse_instant_local, parse_published, utc_day

SEARCH_PATH = "/v1/search"
FETCH_PATH = "/v1/fetch"

# the fields this package builds itself (not every field the API accepts)
SEARCH_FIELDS = frozenset({"query", "as_of", "undated", "tier", "providers", "max_results", "rollout", "view", "use"})
FETCH_FIELDS = frozenset({"pages", "as_of", "max_chars", "offset", "rollout", "use"})
_ALLOWED = {SEARCH_PATH: SEARCH_FIELDS, FETCH_PATH: FETCH_FIELDS}

# a copy basis that promises a `saved_at`: a page or citation on one of these without it is refused
_PROMISED_BASES = frozenset({"capture", "revision", "filing", "version"})


def _refuse(message: str) -> SnapshotGuardError:
    return SnapshotGuardError(message)


def _leading_date(raw: object) -> dt.date | None:
    """The calendar date in the first ten characters of `raw`, or None."""
    if not isinstance(raw, str):
        return None
    try:
        return dt.date.fromisoformat(raw[:10])
    except ValueError:
        return None


class DatedGuard:
    """`as_of` is the cutoff (an aware datetime, or an RFC 3339 string with Z or an offset), held as UTC.

    `pinned=True` lets a request omit `as_of` (the key itself carries the cutoff); a request that has one must
    still equal the cutoff. `allowed_providers` and `read_providers` (default: not checked) limit which
    providers may have answered a search or read a page. Both are opt-in, because the set of providers grows: a
    name this package has not seen is accepted unless you list the ones you accept, for example
    `read_providers={"perplexity", "wikipedia", "arxiv", "sec"}`.

    A copy that was saved after the cutoff is refused whatever the provider: its `saved_at` must not be after the
    cutoff (a copy saved to the day must have its whole day before the cutoff), must be readable when present,
    and must be present when the copy's basis is capture, revision, filing or version.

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
                    self._check_saved(entry, None, None)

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
        saved = parse_instant_local(raw)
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
        """The UTC day of a `published` text, or None if there is none or it cannot be read. A day after
        the cutoff's is refused, and so is unreadable text whose first ten characters are a date after it."""
        published = parse_published(raw)
        day = utc_day(published) if published is not None else None
        if day is not None and day > self._day:
            raise _refuse("stopped: a result is published after the cutoff's UTC day")
        if day is None:
            # text the strict parser cannot read (no zone, no seconds, "+0000", a leap second ...) but that starts
            # with a calendar date after the cutoff's day is refused too
            lead = _leading_date(raw)
            if lead is not None and lead > self._day:
                raise _refuse("stopped: a result's published text starts with a date after the cutoff's UTC day")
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
            if evidence is DateEvidence.PUBLISHED_BEFORE and (day is None or day >= self._day):
                bad = True
            elif evidence is DateEvidence.SAME_DAY and day != self._day:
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
