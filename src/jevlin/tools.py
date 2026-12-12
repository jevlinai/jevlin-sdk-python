"""Tools for agents and RL: `search` and `read`, their JSON Schema definitions, and their JSON observations.

`ToolSet` (with a `Client`) and `AsyncToolSet` (with an `AsyncClient`) give a model two tools, `search(query)` and
`read(url)`, and hold one episode's counters: build one per episode or rollout. A tool call returns an observation,
a JSON object, and never raises for what the model sent (wrong arguments, a call over budget, an unknown tool).
What stops the run raises to the operator unchanged: `AuthError`, `SnapshotGuardError` (a possible leak is never
turned into model input), `ConfigError`, the run budget's `CallCapReached` and `SpendCapReached`, the operator's
own `ValueError`, and anything else.

A tool set is dated or live, decided when it is built:
- dated: the client is pinned (built with `pinned_as_of`, as for a run key) or `as_of` is given (both: they must be
  equal). The cutoff comes from the client or the operator, never from the model: no tool schema has a date, a
  cutoff or a provider field, and an argument outside the schema is refused. A dated search also drops a page timed
  after the cutoff instant, a page whose time it cannot read (a date, any one character and a digit, then anything
  its one timestamp format does not take), and a page dated only by a day that starts at or after it (see
  `after_cutoff`);
- live: neither, and `live=True`. Neither and not live is a ValueError, so nobody gets live tools by accident.

`AnswerKeyGuard` (opt-in) leaves benchmark answer sources out of what the model sees: a search drops a result whose
URL or canonical URL it excludes, and a read of such a URL is refused unsent.

Every check, filter, count and observation is a module-level function shared by both classes: only the client call
differs, so the two cannot drift.
"""
import asyncio
import datetime as dt
import json
import re
import threading
import urllib.parse
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from .aio import AsyncClient
from .client import MIN_SCRUBBED_KEY_LENGTH, REDACTED, Client, _valid_page
from .errors import (
    AuthError,
    CallCapReached,
    ConfigError,
    JevlinError,
    RateLimited,
    RequestRefused,
    ServerError,
    SnapshotGuardError,
    SpendCapReached,
    TransportError,
    UnexpectedResponse,
)
from .timeutil import OVER_PRECISE_US, date_only, instant_of, parse_cutoff, read_stamp
from .types import FetchResult, MergedPage, SearchResult, validate_rollout

__all__ = [
    "DEFAULT_ANSWER_KEY_RULES",
    "AnswerKeyGuard",
    "AsyncToolSet",
    "ToolSet",
    "ToolStats",
]

TOOL_NAMES = ("search", "read")
STYLES = ("openai", "anthropic", "mcp")
# the per-episode defaults
MAX_SEARCHES = 5
MAX_READS = 3
MAX_RESULTS = 10
READ_CHARS = 6000
_BUDGET_LIMIT = 100
_RESULTS_LIMIT = 10
_READ_CHARS_LIMIT = 50_000
_FETCH_MIN_CHARS = 1000  # the client's floor for max_chars: a smaller read_chars asks for this and cuts locally
_QUERY_MAX_BYTES = 4096  # the client's cap: a longer query is the model's error, not the operator's
_URL_MAX = 2048

SEARCH_DESCRIPTION = "Search the web. Returns up to {n} results with a title, URL, snippet and date."
READ_DESCRIPTION = "Read one web page by its URL, from a search result."

_URL_RE = re.compile(r"^https?://\S+$")
# What counts as a digit when the filter decides whether a value is timed: an ASCII digit or any character outside
# ASCII. Not `\d`, whose set grows with each Unicode version Python ships; this way a digit of any script fails closed
# alike on every version.
_DIGIT_LIKE = r"(?:[0-9]|[^\x00-\x7f])"
# The date forms of `timeutil.date_only`, with 9 for a digit position.
_TIMED_DATES = ("9999-99-99", "9999/99/99", "99999999", "9999-W99-9", "9999W999", "9999-W99", "9999W99", "9999-999")
# A timed value: one of those dates, then any one character, then a digit. Only `timeutil.read_stamp` reads its time,
# and what it cannot read is left out.
_TIMED = re.compile(
    "(?:" + "|".join(form.replace("9", _DIGIT_LIKE) for form in _TIMED_DATES) + ")." + _DIGIT_LIKE, re.DOTALL
)
# A timed value with no zone is left out when it is this close before the cutoff, read as UTC: it may have been
# written in a zone west of UTC, which would put it later.
_NO_ZONE_WINDOW_US = 12 * 3600 * 1_000_000
_SAFE = re.compile(r"[^a-z0-9_]")
_NOT_ALNUM = re.compile(r"[^a-z0-9]")
# Each character the key scan reads as a key character, and the character it reads: what `_server_word` keeps of it
# (it lowercases, then keeps ASCII letters and digits). That is an ASCII letter or digit, in lower case, and the two
# characters outside ASCII whose lower case holds one: KELVIN SIGN as k, LATIN CAPITAL LETTER I WITH DOT ABOVE as i.
# A test compares this with `_server_word`'s reading for every code point.
_KEY_CHARS: Mapping[str, str] = MappingProxyType(
    {
        **{c: c.lower() for c in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
        "\u212a": "k",
        "\u0130": "i",
    }
)
# A `<redacted>` already in a text, as the key scan reads it: as many characters, none a letter or a digit.
_REDACTED_MASK = " " * len(REDACTED)
# A read's text that ends inside a copy of the key loses that last part when it holds this many of the key's first
# letters and digits or more.
_CUT_PART_MIN = 4
# The most times the key scan reads one text, as a copy can surround another: a text in which the last read still
# finds one becomes `<redacted>` whole.
_KEY_ROUNDS = 4
# reasons a read can fail, as the observation's status
READ_FAILED: Mapping[str, str] = MappingProxyType(
    {"blocked": "blocked", "not_saved_at_as_of": "no_content", "unrendered": "no_content"}
)

_INVALID_QUERY = "invalid arguments: give query as a non-empty string"
_INVALID_URL = "invalid arguments: give url as one http(s) URL"

Observation = dict[str, object]


# ---------------------------------------------------------------------------------------------- the cutoff


def after_cutoff(published: object, cutoff: dt.datetime) -> bool:
    """True when a page whose raw `published` text is `published` must be left out at the cutoff instant `cutoff`.

    The text is read after stripping surrounding white space, the same way on every Python version (no
    `fromisoformat`, and no pattern whose digits follow the Unicode version):
    - Date-only, a day D, after one trailing `Z` or `z` is removed: `YYYY-MM-DD`, `YYYY/MM/DD`, `YYYYMMDD`,
      `YYYY-Www-D` or `YYYYWwwD` (an ISO week day), `YYYY-Www` or `YYYYWww` (an ISO week, read as its last day) or
      `YYYY-DDD` (an ordinal day). Left out when D at 00:00Z is at or after the cutoff. At a cutoff later in the day,
      a page dated that day is ambiguous (it may come from that morning), so it is kept. At a midnight cutoff,
      T = D 00:00Z, the page can only come from T or later, so it is left out. A day after the cutoff's day is left
      out too, as the cutoff guard would refuse it.
    - Timed (a date in one of those forms, then any one character, then a digit, where any non-ASCII character counts
      as a digit): read only by the timestamp format of `timeutil.read_stamp` (`YYYY-MM-DD`, then `T`, `t` or a
      space, then `hh:mm`, optionally `:ss` and a fraction, then `Z`, `z`, an offset or no zone, in ASCII digits).
      Left out when its instant is strictly after the cutoff, so an equal instant is kept. A trailing `Z` or `z`
      reads as UTC (this filter stops leaks, so a lowercase `z` must not slip through). A value with no zone is read
      as UTC, and since it may have been written in a zone west of UTC, it is left out when that reading is 12 hours
      or less before the cutoff (at or after the cutoff minus 12 hours). A timed value that format cannot read
      (another date form or separator, 24:00, a leap second, a zone name, a non-ASCII digit, a field out of range)
      is left out on every day.
    - Anything else (missing, not a string, other text): kept, and left to the cutoff guard's day check.

    `cutoff` with no UTC offset (`utcoffset()` is None) reads as UTC. Nothing here raises.
    """
    if not isinstance(published, str):
        return False
    text = published.strip()
    try:
        if cutoff.utcoffset() is None:
            cutoff = cutoff.replace(tzinfo=dt.timezone.utc)
        day = date_only(text[:-1] if text[-1:] in ("Z", "z") else text)
        if day is not None:
            return dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc) >= cutoff
        return _TIMED.match(text) is not None and _timed_after(text, cutoff)
    except (ArithmeticError, ValueError, TypeError):
        return False


def _timed_after(text: str, cutoff: dt.datetime) -> bool:
    """`after_cutoff` for a timed value: True when the timestamp format cannot read it. A fraction (in the time or in
    the offset) is read to its first 6 digits, the most a microsecond count holds. When a digit that is not zero is
    cut off, the value written can be less than 2 microseconds after the one read, so such a value is left out from 2
    microseconds before the cutoff: it might be after it. An exactly equal instant written with a zone and no extra
    digits is kept. A value with no zone is read as UTC but may have been written in a zone west of UTC, so it is
    left out from 12 hours before the cutoff (`_NO_ZONE_WINDOW_US`), with the 2 microseconds on top when it has extra
    digits. Instants are compared as integers, so no value overflows."""
    stamp = read_stamp(text)
    if stamp is None:
        return True
    instant, limit = stamp.instant(), instant_of(cutoff)
    if stamp.offset_us is None:
        limit -= _NO_ZONE_WINDOW_US
        if stamp.over_precise:
            limit -= OVER_PRECISE_US
        return instant >= limit
    if stamp.over_precise:
        return instant >= limit - OVER_PRECISE_US
    return instant > limit


# ---------------------------------------------------------------------------------------------- the answer-key guard

DEFAULT_ANSWER_KEY_RULES: tuple[tuple[str, str], ...] = (
    ("huggingface.co", "/datasets/"),
    ("huggingface.co", "/api/datasets/"),
    ("datasets-server.huggingface.co", ""),
    ("hf.co", "/datasets/"),
    ("github.com", ""),
    ("gist.github.com", ""),
    ("raw.githubusercontent.com", ""),
    ("gist.githubusercontent.com", ""),
    ("media.githubusercontent.com", ""),
    ("kaggle.com", ""),
    ("paperswithcode.com", ""),
)

_LDH_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_HOST_MAX = 253  # a DNS name's length, without its trailing dot
_EMBEDDED_URL = re.compile(r"https?:/+", re.IGNORECASE)
_EMBEDDED_MAX = 8
_TRANSLATE_PROXY = ".translate.goog"


def _canonical_host(host: str) -> str | None:
    """A host as the guard compares it: IDNA-encoded (nameprep folds case and width, and the ideographic full
    stops are dots), then IDNA-decoded (`xn--` labels to Unicode, checked to round-trip), lowercased, with one
    trailing dot removed. None if the codec refuses it or a label is empty."""
    try:
        decoded = host.encode("idna").decode("idna")
    except UnicodeError:
        return None
    decoded = decoded.lower()
    if decoded.endswith("."):
        decoded = decoded[:-1]
    if not decoded or any(not label for label in decoded.split(".")):
        return None
    return decoded


def _normal_path(path: str) -> str:
    """The path as a server most likely reads it, lowercased: percent-escapes decoded once, runs of slashes
    collapsed, and `.` and `..` segments removed (RFC 3986 5.2.4). Each step can only widen what a rule matches."""
    segments = urllib.parse.unquote(path).split("/")
    out: list[str] = []
    for seg in segments:
        if seg in ("", "."):
            continue
        if seg == "..":
            if out:
                out.pop()
            continue
        out.append(seg)
    trailing = bool(out) and segments[-1] in ("", ".", "..")
    return ("/" + "/".join(out) + ("/" if trailing else "")).lower()


def _rule(value: object, field: str) -> tuple[tuple[str, str], tuple[str, str]]:
    """(the rule as given, the rule as matched). A ValueError names the field, never the value."""
    if isinstance(value, (str, bytes)) or not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError(f"each rule in {field} is a pair (host, path_prefix)")
    host, prefix = value
    if not isinstance(host, str) or not host or host.endswith("."):
        raise ValueError(f"a rule's host in {field} is a hostname")
    try:
        ace = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ValueError(f"a rule's host in {field} is a hostname") from None
    canonical = _canonical_host(host)
    if canonical is None or len(ace) > 253 or not all(_LDH_LABEL.fullmatch(label) for label in ace.split(".")):
        raise ValueError(f"a rule's host in {field} is a hostname")
    if not isinstance(prefix, str) or not (prefix == "" or prefix.startswith("/")):
        raise ValueError(f"a rule's path prefix in {field} is empty or starts with /")
    return (host, prefix), (canonical, _normal_path(prefix) if prefix else "")


def _rules(values: object, field: str) -> list[tuple[tuple[str, str], tuple[str, str]]]:
    if isinstance(values, (str, bytes, Mapping)) or not isinstance(values, Iterable):
        raise ValueError(f"{field} is a sequence of (host, path_prefix) pairs")
    return [_rule(v, field) for v in values]


def _translated_host(host: str) -> str | None:
    """The host a translation proxy host stands for, or None. In `<labels>.translate.goog`, `--` stands for a hyphen
    and `-` for a dot: `github-com.translate.goog` serves github.com, `my--site-com.translate.goog` my-site.com."""
    if not host.endswith(_TRANSLATE_PROXY) or len(host) == len(_TRANSLATE_PROXY):
        return None
    encoded = host[: -len(_TRANSLATE_PROXY)]
    return _canonical_host("-".join(piece.replace("-", ".") for piece in encoded.split("--")))


class AnswerKeyGuard:
    """Leaves benchmark answer sources out of what a model sees: a heuristic for RL training, not a security
    boundary. Opt-in: nothing uses it unless it is passed as `guard=` to a tool set.

    A rule is a pair `(host, path_prefix)`. A URL is excluded when it is an http or https URL whose host equals a
    rule's host or ends with `.` and it, and whose path starts with the rule's prefix (`""` matches any path), or
    when its path or query holds such a URL (an archive or a redirect wrapping an answer source). A translation
    proxy host (`github-com.translate.goog`) is also checked as the host it serves (github.com). A URL with no
    scheme (`github.com/x`, `//github.com/x`) is read as an https URL.
    `rules` replaces the defaults (`DEFAULT_ANSWER_KEY_RULES`); `extra` adds to them. Each rule is checked: the
    host is a hostname (IDN hosts in either form) and the prefix is empty or starts with `/`, else ValueError.

    The host is compared percent-decoded once, lowercased, IDNA-normalized, without one trailing dot, userinfo or
    port; the path is compared percent-decoded, with dot segments and repeated slashes removed, lowercased. A URL
    that cannot be parsed (not a string, a backslash, no host, a host over 253 characters, one still escaped after
    decoding, or one the IDNA codec refuses) is excluded: it fails closed.
    """

    __slots__ = ("_rules", "_match")

    def __init__(
        self,
        rules: Iterable[tuple[str, str]] = DEFAULT_ANSWER_KEY_RULES,
        *,
        extra: Iterable[tuple[str, str]] = (),
    ) -> None:
        checked = _rules(rules, "rules") + _rules(extra, "extra")
        self._rules: tuple[tuple[str, str], ...] = tuple(given for given, _ in checked)
        self._match: tuple[tuple[str, str], ...] = tuple(matched for _, matched in checked)

    @property
    def rules(self) -> tuple[tuple[str, str], ...]:
        """The rules in force, as given."""
        return self._rules

    def __repr__(self) -> str:
        return f"AnswerKeyGuard({len(self._rules)} rules)"

    def excludes(self, url: object) -> bool:
        """True when `url` is an answer source under these rules, or cannot be parsed."""
        if not isinstance(url, str) or "\\" in url:
            return True  # parsers disagree on a backslash: fail closed
        try:
            parts = urllib.parse.urlsplit(url)
            hostless = True
            if parts.scheme == "" or "." in parts.scheme:
                # a search result may give a URL with no scheme (`host/path`, `//host/path`, `host:port/path`): it
                # is read as https; with no host, it reaches nothing
                parts = urllib.parse.urlsplit(("https:" if url.startswith("//") else "https://") + url)
                hostless = False
        except ValueError:
            return True
        if parts.scheme not in ("http", "https"):
            return False
        return self._excludes_split(parts, hostless=hostless) or self._wraps_an_excluded_url(parts)

    def _excludes_split(self, parts: urllib.parse.SplitResult, *, hostless: bool) -> bool:
        """`excludes` for one parsed http(s) URL, its rules only. `hostless` is the answer for a URL with no host."""
        hostname = parts.hostname
        if hostname is None:
            return hostless
        if len(hostname.removesuffix(".")) > _HOST_MAX:
            return True  # no DNS name is longer, and the IDNA codec's time grows with the length
        if "%" in hostname:
            # a WHATWG parser (browsers, renderers) decodes percent-escapes in a host; urlsplit keeps them
            try:
                hostname = urllib.parse.unquote(hostname, errors="strict")
            except UnicodeDecodeError:
                return True
            if "%" in hostname:
                return True  # still escaped after one decoding: fail closed
        host = _canonical_host(hostname)
        if host is None:
            return True
        path = _normal_path(parts.path)
        if self._matches(host, path):
            return True
        proxied = _translated_host(host)
        return proxied is not None and self._matches(proxied, path)

    def _matches(self, host: str, path: str) -> bool:
        return any((host == h or host.endswith("." + h)) and path.startswith(p) for h, p in self._match)

    def _wraps_an_excluded_url(self, parts: urllib.parse.SplitResult) -> bool:
        """True when the URL's path or query (percent-decoded) holds an http or https URL that is excluded, as an
        archive or a redirect wraps one (also written `https:/`, with one slash, as archives do). An embedded URL
        with no host is not excluded; with a backslash it is. More than 8 embedded URLs fail closed, which keeps
        the work linear in the URL's length."""
        inner = urllib.parse.unquote(parts.path) + "?" + urllib.parse.unquote(parts.query)
        for n, m in enumerate(_EMBEDDED_URL.finditer(inner), 1):
            if n > _EMBEDDED_MAX:
                return True
            rest = inner[m.end() :]
            if "\\" in rest:
                return True
            try:
                embedded = urllib.parse.urlsplit("https://" + rest)
            except ValueError:
                return True
            if self._excludes_split(embedded, hostless=False):
                return True
        return False


# ---------------------------------------------------------------------------------------------- definitions


def _schema(field: str) -> dict[str, object]:
    return {
        "type": "object",
        "properties": {field: {"type": "string", "minLength": 1}},
        "required": [field],
        "additionalProperties": False,
    }


def definitions(style: str, max_results: int = MAX_RESULTS) -> list[dict[str, object]]:
    """The two tools' definitions in one style: "openai" (`{"type": "function", "function": {...}}`),
    "anthropic" (`input_schema`) or "mcp" (`inputSchema`). A fresh list each call. Another style is a ValueError."""
    tools = (
        ("search", SEARCH_DESCRIPTION.format(n=max_results), _schema("query")),
        ("read", READ_DESCRIPTION, _schema("url")),
    )
    if style == "openai":
        return [
            {"type": "function", "function": {"name": n, "description": d, "parameters": s}} for n, d, s in tools
        ]
    if style == "anthropic":
        return [{"name": n, "description": d, "input_schema": s} for n, d, s in tools]
    if style == "mcp":
        return [{"name": n, "description": d, "inputSchema": s} for n, d, s in tools]
    raise ValueError('style is "openai", "anthropic" or "mcp"')


# ---------------------------------------------------------------------------------------------- configuration


class RolloutLike(Protocol):
    """What `rollout=` takes: a `RolloutTag` (its `to_wire()` is checked as the client checks a rollout)."""

    def to_wire(self) -> Mapping[str, str]: ...


@dataclass(frozen=True, slots=True)
class _Config:
    cutoff: dt.datetime | None  # the cutoff instant (dated), None when live
    as_of: dt.datetime | None  # what each call passes as as_of: the operator's, or None (the client's pin)
    rollout: tuple[tuple[str, str], ...] | None
    max_searches: int
    max_reads: int
    max_results: int
    read_chars: int
    guard: AnswerKeyGuard | None

    def rollout_wire(self) -> dict[str, str] | None:
        return None if self.rollout is None else dict(self.rollout)

    def fetch_chars(self) -> int:
        return max(self.read_chars, _FETCH_MIN_CHARS)

    def describe(self) -> str:
        mode = "live" if self.cutoff is None else f"dated, cutoff={self.cutoff.isoformat()}"
        return f"{mode}, max_searches={self.max_searches}, max_reads={self.max_reads}"


def _bounded(name: str, value: object, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an int from {low} to {high}")
    return value


def _configure(
    pinned: dt.datetime | None,
    as_of: dt.datetime | str | None,
    live: object,
    rollout: object,
    max_searches: object,
    max_reads: object,
    max_results: object,
    read_chars: object,
    guard: object,
) -> _Config:
    if not isinstance(live, bool):
        raise ValueError("live must be a bool")
    cutoff = None if as_of is None else parse_cutoff(as_of)
    if pinned is not None and cutoff is not None and cutoff != pinned:
        raise ValueError("as_of must be the client's pinned_as_of")
    dated = pinned is not None or cutoff is not None
    if not dated and not live:
        raise ValueError("a ToolSet is dated (a pinned client or as_of) or explicitly live=True")
    if dated and live:
        raise ValueError("a ToolSet is dated (a pinned client or as_of) or live=True, not both")
    wire: tuple[tuple[str, str], ...] | None = None
    if rollout is not None:
        to_wire = getattr(rollout, "to_wire", None)
        if not callable(to_wire):
            raise ValueError("rollout must be a RolloutTag or None")
        wire = tuple(validate_rollout(to_wire()).items())
    if guard is not None and not isinstance(guard, AnswerKeyGuard):
        raise ValueError("guard must be an AnswerKeyGuard or None")
    return _Config(
        cutoff=cutoff if cutoff is not None else pinned,
        as_of=cutoff,
        rollout=wire,
        max_searches=_bounded("max_searches", max_searches, 0, _BUDGET_LIMIT),
        max_reads=_bounded("max_reads", max_reads, 0, _BUDGET_LIMIT),
        max_results=_bounded("max_results", max_results, 1, _RESULTS_LIMIT),
        read_chars=_bounded("read_chars", read_chars, 1, _READ_CHARS_LIMIT),
        guard=guard,
    )


# ---------------------------------------------------------------------------------------------- counters


@dataclass(frozen=True, slots=True)
class ToolStats:
    """One tool set's counters. `searches` and `reads` count the calls sent (or tried: a call that failed on the
    way still counts); `dropped_after_cutoff_instant` the search results and read pages left out for their time
    (see `after_cutoff`); `dropped_answer_key` the search results and read pages the guard left out once received;
    `refused_answer_key` the reads it refused (not sent, and not counted in `reads`)."""

    searches: int
    reads: int
    dropped_after_cutoff_instant: int
    dropped_answer_key: int
    refused_answer_key: int


@dataclass(slots=True)
class _Counters:
    searches: int = 0
    reads: int = 0
    dropped_after_cutoff_instant: int = 0
    dropped_answer_key: int = 0
    refused_answer_key: int = 0

    def snapshot(self) -> ToolStats:
        return ToolStats(
            self.searches,
            self.reads,
            self.dropped_after_cutoff_instant,
            self.dropped_answer_key,
            self.refused_answer_key,
        )


# ---------------------------------------------------------------------------------------------- arguments


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("a repeated key")
    return dict(pairs)


def _arguments(arguments: object) -> Mapping[object, object] | None:
    """The call's arguments as a mapping: a mapping as given, or a JSON object text (a repeated key, invalid JSON
    or another JSON type is None)."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments, object_pairs_hook=_no_duplicates)
        except (ValueError, RecursionError):
            return None
    return arguments if isinstance(arguments, Mapping) else None


def _only(arguments: object, field: str) -> object:
    """The value of `field` when the arguments hold exactly that one field; else None."""
    args = _arguments(arguments)
    if args is None or set(args) != {field}:
        return None
    return args[field]


def _query_of(arguments: object) -> str | None:
    q = _only(arguments, "query")
    if not isinstance(q, str) or not q.strip():
        return None
    try:
        size = len(q.encode("utf-8"))
    except UnicodeError:  # a lone surrogate from a JSON escape
        return None
    return q if size <= _QUERY_MAX_BYTES else None


def _url_of(arguments: object) -> str | None:
    url = _only(arguments, "url")
    if not isinstance(url, str) or not _URL_RE.match(url) or len(url) > _URL_MAX:
        return None
    try:
        _valid_page(url)  # what the client would refuse is the model's error too
        host = urllib.parse.urlsplit(url).hostname
    except ValueError:
        return None
    if host is None or "%" in host:
        return None  # a percent-escaped host reads differently in different URL parsers
    return url


# ---------------------------------------------------------------------------------------------- observations


def _error(text: str) -> Observation:
    return {"status": "error", "error": text}


def _budget_exhausted() -> Observation:
    return _error("budget exhausted")


def _not_available() -> Observation:
    return _error("tool not available")


def _source_excluded(url: str, client: Client) -> Observation:
    """A read the answer-key guard refused or withheld: only the URL asked for, redacted (`_shown`)."""
    shown = _shown(client, url)
    return {"read_id": None, "ref": None, "status": "error", "url": shown, "title": None, "text": "", "error": "source excluded"}


def _safe(v: object) -> str:
    """A server's status or reason, as `[a-z0-9_]{1,40}`."""
    return _SAFE.sub("", (v if isinstance(v, str) else "missing").lower())[:40] or "unknown"


def _server_word(client: Client, value: str | None) -> str:
    """A server's page status or failure reason as an observation shows it (`_safe`), or "unknown" when it holds
    this client's key: whole (the client's `_unechoed`), where the client's response scrub put `<redacted>` in its
    place, or as its ASCII letters and digits in order with only other characters between them, looked for before
    `_safe` cuts the text to 40 characters."""
    if value is None:
        return _safe(value)
    if client._unechoed(value) is None or REDACTED in value:
        return "unknown"
    key = _NOT_ALNUM.sub("", client._key.reveal().lower())
    if key and key in _NOT_ALNUM.sub("", value.lower()):
        return "unknown"
    return _safe(value)


def _key_letters(client: Client) -> str:
    """What `_redact_key` looks for: the client's key as `_server_word` reads it, its ASCII letters and digits in
    order, lowercased. Empty (nothing is looked for) when they number fewer than `MIN_SCRUBBED_KEY_LENGTH`, as the
    client's own response scrub leaves a short key alone, so that a short test key cannot blank ordinary text."""
    letters = _NOT_ALNUM.sub("", client._key.reveal().lower())
    return letters if len(letters) >= MIN_SCRUBBED_KEY_LENGTH else ""


def _fallbacks(key: str) -> list[int]:
    """The Knuth-Morris-Pratt table of `key`: for each prefix, the length of its longest proper prefix that is also
    its suffix."""
    table = [0] * len(key)
    k = 0
    for i in range(1, len(key)):
        while k and key[i] != key[k]:
            k = table[k - 1]
        if key[i] == key[k]:
            k += 1
        table[i] = k
    return table


def _key_copies(text: str, key: str, table: list[int]) -> tuple[list[tuple[int, int]], tuple[int, int] | None]:
    """The spans (start, end) of the copies of `key` in `text`, overlapping copies joined into one span; and the span
    of the part of a copy that `text` ends inside, when that part holds at least `_CUT_PART_MIN` key characters (else
    None). Each character is read as `_KEY_CHARS` says; a `<redacted>` in `text` is read as other characters. Only
    the indices of the last `len(key)` key characters are kept, so what the scan keeps is bounded by the key; a text
    that holds a `<redacted>` is copied once to mask it."""
    masked = text.replace(REDACTED, _REDACTED_MASK)  # as long as `text`, so every index stays
    spans: list[tuple[int, int]] = []
    at: deque[int] = deque(maxlen=len(key))  # the index in `text` of each of the last key characters read
    k = 0  # how many key characters the key characters read so far end with
    key_char = _KEY_CHARS.get
    for i, ch in enumerate(masked):
        c = key_char(ch)
        if c is None:
            continue  # anything else may stand between two key characters
        at.append(i)
        while k and c != key[k]:
            k = table[k - 1]
        if c == key[k]:
            k += 1
        if k == len(key):
            start = at[-k]
            if spans and start < spans[-1][1]:
                spans[-1] = (spans[-1][0], i + 1)
            else:
                spans.append((start, i + 1))
            k = table[k - 1]
    return spans, ((at[-k], at[-1] + 1) if k >= _CUT_PART_MIN else None)


def _replaced(text: str, spans: Iterable[tuple[int, int]]) -> str:
    """`text` with each span (in order, none overlapping) replaced by `<redacted>`."""
    parts: list[str] = []
    end = 0
    for start, stop in spans:
        parts.extend((text[end:start], REDACTED))
        end = stop
    parts.append(text[end:])
    return "".join(parts)


def _redact_key(text: str, key: str, *, cut: bool = False) -> str:
    """`text` with every copy of the client's key replaced by `<redacted>` (the client's `REDACTED`). `key` is
    `_key_letters(client)`; when it is empty, `text` is returned as it is.

    A copy is what `_server_word` looks for: a span of `text` that holds the key's ASCII letters and digits in
    order, in any case, with only other characters between them (none, or any number: punctuation, spaces, line
    ends, characters outside ASCII). Each character is read as `_server_word` reads it (`_KEY_CHARS`), so a KELVIN
    SIGN counts as k and a LATIN CAPITAL LETTER I WITH DOT ABOVE as i. A copy starts at its first key character and
    ends at its last; the characters around it stay. A letter between two key characters breaks a copy, so an HTML
    tag such as `<b>` there does, while `<!-- -->` does not. Overlapping or repeated copies are all replaced,
    overlapping ones by one `<redacted>`. A `<redacted>` already in `text` (from the client's response scrub, or
    from this one) is read as other characters, so a key split around a copy of itself is found too: the text is
    read again after each replacement, at most `_KEY_ROUNDS` times, and a text in which the last read still finds a
    copy becomes `<redacted>` whole.

    With `cut` (a read's text, which the service cuts at the length the request asks for), a text that ends inside a
    copy also loses that last part, from its first key character, when it holds at least `_CUT_PART_MIN` of the
    key's letters and digits.

    The work is linear in the text's length plus the key's: each read is one Knuth-Morris-Pratt pass that takes each
    character once. No regular expression is built from the key (the `re` module caches compiled patterns, and the
    pattern would hold the key).

    Not covered: other look-alike characters outside ASCII, such as fullwidth digits or Cyrillic letters. They count
    as other characters, so a copy with one in place of a key character is not found."""
    if not key:
        return text
    table = _fallbacks(key)
    for _ in range(_KEY_ROUNDS):
        spans, tail = _key_copies(text, key, table)
        if not spans:
            return _replaced(text, [tail]) if cut and tail is not None else text
        text = _replaced(text, spans)
    return REDACTED


def _shown(client: Client, value: str, *, cut: bool = False) -> str:
    """A server's string as an observation shows it: copies of the client's key redacted (`_redact_key`), then
    `_text`. The key's letters are held only in the frames of `_redact_key` and the functions it calls, and the scan
    itself never raises, so an error raised later while an observation is built does not show them in its locals.
    An exception that arrives from outside while the scan runs (`KeyboardInterrupt`, a timeout raised by a signal
    handler, `MemoryError`) may show them in the locals of those frames, as the client's own response scrub
    (`_scrub`) and `_server_word` may show the key."""
    return _text(_redact_key(value, _key_letters(client), cut=cut))


def _text(value: str) -> str:
    """A server's string as an observation carries it: a lone surrogate (valid in JSON, as `\\ud83d`, but not in
    UTF-8, as when a service cuts a UTF-16 string inside a pair) becomes `?`, so the observation always encodes."""
    return value.encode("utf-8", "replace").decode("utf-8")


def _day(published: dt.datetime | None) -> str | None:
    """A result's date as the model sees it: the UTC day of its parsed `published`, or None."""
    return None if published is None else published.astimezone(dt.timezone.utc).date().isoformat()


def _observed_error(exc: BaseException) -> str | None:
    """The short text the model sees for what the service did; None for what must raise to the operator."""
    if isinstance(exc, (AuthError, SnapshotGuardError, ConfigError, CallCapReached, SpendCapReached)):
        return None
    if isinstance(exc, TransportError):
        return "transport error"
    if isinstance(exc, RateLimited):
        return "rate limited"
    if isinstance(exc, (ServerError, RequestRefused)):
        status = exc.status
        return f"http {status}" if isinstance(status, int) and not isinstance(status, bool) else "unreadable response"
    if isinstance(exc, UnexpectedResponse):
        return "unreadable response"
    return None


def _compact(observation: Observation) -> str:
    """An observation as compact JSON text, non-ASCII kept as is."""
    return json.dumps(observation, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True, slots=True)
class _Admitted:
    ident: str  # "s<n>" or "p<n>"
    value: str  # the query or the URL


def _admit_search(cfg: _Config, counters: _Counters, arguments: object) -> _Admitted | Observation:
    """The budget, then the arguments; an admitted search is counted before it is sent."""
    if counters.searches >= cfg.max_searches:
        return _budget_exhausted()
    query = _query_of(arguments)
    if query is None:
        return _error(_INVALID_QUERY)
    counters.searches += 1
    return _Admitted(f"s{counters.searches}", query)


def _admit_read(cfg: _Config, counters: _Counters, arguments: object, client: Client) -> _Admitted | Observation:
    """The budget, then the arguments, then the guard (refused unsent, not counted in reads); an admitted read is
    counted before it is sent."""
    if counters.reads >= cfg.max_reads:
        return _budget_exhausted()
    url = _url_of(arguments)
    if url is None:
        return _error(_INVALID_URL)
    if cfg.guard is not None and cfg.guard.excludes(url):
        counters.refused_answer_key += 1
        return _source_excluded(url, client)
    counters.reads += 1
    return _Admitted(f"p{counters.reads}", url)


def _search_base(admitted: _Admitted) -> Observation:
    return {"search_id": admitted.ident, "status": "error", "query": admitted.value, "results": []}


def _search_failed(admitted: _Admitted, text: str) -> Observation:
    obs = _search_base(admitted)
    obs["error"] = text
    return obs


def _guard_drops(guard: AnswerKeyGuard, page: MergedPage) -> bool:
    return guard.excludes(page.url) or (page.canonical_url is not None and guard.excludes(page.canonical_url))


def _search_observation(
    cfg: _Config, admitted: _Admitted, result: SearchResult, client: Client
) -> tuple[Observation, int, int]:
    """(the observation, results dropped for their time, results dropped by the guard). The time filter reads each
    merged entry's raw `published` text, at the same index as the typed page. A result's title, URL and snippet
    are shown with copies of the client's key redacted (`_shown`); `max_results` keeps whole results, so the cut
    splits no text."""
    obs = _search_base(admitted)
    raw = result.raw.get("merged")
    wires: object = [] if raw is None else raw
    if not isinstance(wires, list) or len(wires) != len(result.merged):
        obs["error"] = "unreadable response"
        return obs, 0, 0
    kept: list[MergedPage] = []
    after = excluded = 0
    for page, wire in zip(result.merged, wires):
        published = wire.get("published") if isinstance(wire, dict) else None
        if cfg.cutoff is not None and after_cutoff(published, cfg.cutoff):
            after += 1
        elif cfg.guard is not None and _guard_drops(cfg.guard, page):
            excluded += 1
        else:
            kept.append(page)
    sid = admitted.ident
    results: list[Observation] = [
        {
            "ref": f"{sid}.r{k}",
            "title": _shown(client, p.title),
            "url": _shown(client, p.url),
            "snippet": _shown(client, p.snippet),
            "date": _day(p.published),
        }
        for k, p in enumerate(kept[: cfg.max_results], 1)
    ]
    obs["results"] = results
    obs["status"] = "ok" if results else "no_results"
    return obs, after, excluded


def _read_base(admitted: _Admitted, client: Client) -> Observation:
    """A read's observation before its page: the URL asked for, which every read observation repeats, redacted
    (`_shown`)."""
    url = _shown(client, admitted.value)
    return {"read_id": admitted.ident, "ref": admitted.ident, "status": "error", "url": url, "title": None, "text": ""}


def _read_failed(admitted: _Admitted, text: str, client: Client) -> Observation:
    obs = _read_base(admitted, client)
    obs["error"] = text
    return obs


def _read_observation(
    cfg: _Config, admitted: _Admitted, result: FetchResult, client: Client
) -> tuple[Observation, int, int]:
    """(the observation, pages withheld for their time, pages withheld by the guard). A dated read withholds a page
    published after the cutoff instant (`after_cutoff`, on the raw page's `published`) as `no_content`, as a page
    not saved at the cutoff is. With a guard, a page whose returned `url` it excludes is withheld as "source
    excluded", showing only the URL asked for. The read was sent, so it stays counted.

    Copies of the client's key are redacted (`_shown`) in the title, in the URL asked for (`_read_base`,
    `_source_excluded`) and in the text. The text is redacted before it is cut to `read_chars`, so a copy across
    that cut is found whole. Its end counts as a cut (`_redact_key` with `cut`), since the service cuts a page at
    the characters the request asks for (`fetch_chars`); a longer text is first cut there, which also bounds the
    work."""
    obs = _read_base(admitted, client)
    wires = result.raw.get("pages")
    if len(result.pages) != 1 or not isinstance(wires, list) or len(wires) != 1 or not isinstance(wires[0], dict):
        obs["error"] = "unreadable response"
        return obs, 0, 0
    page, wire = result.pages[0], wires[0]
    if cfg.cutoff is not None and after_cutoff(wire.get("published"), cfg.cutoff):
        obs["status"] = "no_content"
        return obs, 1, 0
    guard = cfg.guard
    if guard is not None and any(u is not None and guard.excludes(u) for u in (page.url, wire.get("url"))):
        return _source_excluded(admitted.value, client), 0, 1  # a redirect or shortener led to an answer source
    status = page.status
    if status == "ok":
        text = page.text if page.text is not None else ""
        obs["title"] = None if page.title is None else _shown(client, page.title)
        if text.strip():
            obs["status"] = "ok"
            obs["text"] = _shown(client, text[: cfg.fetch_chars()], cut=True)[: cfg.read_chars]
        else:
            obs["status"] = "no_content"
    elif status == "failed" and page.reason is not None and page.reason in READ_FAILED:
        obs["status"] = READ_FAILED[page.reason]
    elif status == "failed":
        obs["error"] = "read failed: " + _server_word(client, page.reason)
    elif status == "not_recent":
        obs["error"] = "not a page that a search returned"
    else:
        obs["error"] = "page status " + _server_word(client, status)
    return obs, 0, 0


def _count_drops(counters: _Counters, after: int, excluded: int) -> None:
    counters.dropped_after_cutoff_instant += after
    counters.dropped_answer_key += excluded


# ---------------------------------------------------------------------------------------------- the tool sets


class ToolSet:
    """The `search` and `read` tools over a `Client`, for one episode or rollout (it holds the episode's counters).

    `ToolSet(client, *, as_of=None, live=False, rollout=None, max_searches=5, max_reads=3, max_results=10,
    read_chars=6000, guard=None)`. Dated or live as the module docstring says. `max_searches` and `max_reads` are
    ints from 0 to 100; `max_results` from 1 to 10 (the observation keeps the first `max_results` kept results);
    `read_chars` from 1 to 50,000 (a read's text is cut to it); `rollout` a `RolloutTag` or None (sent with each
    call); `guard` an `AnswerKeyGuard` or None.

    `call(name, arguments)` takes a dict or a JSON object text and returns the observation as compact JSON;
    `search(query)` and `read(url)` return it as a dict; `stats()` gives the counters. It counts under a lock, so
    threads may share one.
    """

    def __init__(
        self,
        client: Client,
        *,
        as_of: dt.datetime | str | None = None,
        live: bool = False,
        rollout: RolloutLike | None = None,
        max_searches: int = MAX_SEARCHES,
        max_reads: int = MAX_READS,
        max_results: int = MAX_RESULTS,
        read_chars: int = READ_CHARS,
        guard: AnswerKeyGuard | None = None,
    ) -> None:
        if not isinstance(client, Client):
            raise ValueError("client must be a jevlin Client (an AsyncClient goes to AsyncToolSet)")
        self._cfg = _configure(
            client._pinned_as_of, as_of, live, rollout, max_searches, max_reads, max_results, read_chars, guard
        )
        self._client = client
        self._counters = _Counters()
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"ToolSet({self._cfg.describe()})"

    def definitions(self, style: str) -> list[dict[str, object]]:
        """See `definitions`."""
        return definitions(style, self._cfg.max_results)

    def stats(self) -> ToolStats:
        with self._lock:
            return self._counters.snapshot()

    def call(self, name: str, arguments: object) -> str:
        """One tool call by name: the observation as compact JSON. An unknown name is "tool not available"."""
        if name == "search":
            return _compact(self._search(arguments))
        if name == "read":
            return _compact(self._read(arguments))
        return _compact(_not_available())

    def search(self, query: str) -> Observation:
        return self._search({"query": query})

    def read(self, url: str) -> Observation:
        return self._read({"url": url})

    def _search(self, arguments: object) -> Observation:
        cfg = self._cfg
        with self._lock:
            admitted = _admit_search(cfg, self._counters, arguments)
        if not isinstance(admitted, _Admitted):
            return admitted
        try:
            result = self._client.search(
                admitted.value,
                view="merged",
                max_results=cfg.max_results,
                as_of=cfg.as_of,
                rollout=cfg.rollout_wire(),
            )
        except JevlinError as exc:
            text = _observed_error(exc)
            if text is None:
                raise
            return _search_failed(admitted, text)
        obs, after, excluded = _search_observation(cfg, admitted, result, self._client)
        with self._lock:
            _count_drops(self._counters, after, excluded)
        return obs

    def _read(self, arguments: object) -> Observation:
        cfg = self._cfg
        with self._lock:
            admitted = _admit_read(cfg, self._counters, arguments, self._client)
        if not isinstance(admitted, _Admitted):
            return admitted
        try:
            result = self._client.fetch(
                [admitted.value], max_chars=cfg.fetch_chars(), as_of=cfg.as_of, rollout=cfg.rollout_wire()
            )
        except JevlinError as exc:
            text = _observed_error(exc)
            if text is None:
                raise
            return _read_failed(admitted, text, self._client)
        obs, after, excluded = _read_observation(cfg, admitted, result, self._client)
        with self._lock:
            _count_drops(self._counters, after, excluded)
        return obs


class AsyncToolSet:
    """`ToolSet` over an `AsyncClient`: the same constructor, definitions and observations; `call`, `search` and
    `read` are coroutines. The counters are checked and incremented under an `asyncio.Lock` that is never held
    across the call to the client, so calls run concurrently up to the client's `max_concurrency`."""

    def __init__(
        self,
        client: AsyncClient,
        *,
        as_of: dt.datetime | str | None = None,
        live: bool = False,
        rollout: RolloutLike | None = None,
        max_searches: int = MAX_SEARCHES,
        max_reads: int = MAX_READS,
        max_results: int = MAX_RESULTS,
        read_chars: int = READ_CHARS,
        guard: AnswerKeyGuard | None = None,
    ) -> None:
        if not isinstance(client, AsyncClient):
            raise ValueError("client must be a jevlin AsyncClient (a Client goes to ToolSet)")
        self._cfg = _configure(
            client._client._pinned_as_of, as_of, live, rollout, max_searches, max_reads, max_results, read_chars, guard
        )
        self._client = client
        self._counters = _Counters()
        self._lock = asyncio.Lock()

    def __repr__(self) -> str:
        return f"AsyncToolSet({self._cfg.describe()})"

    def definitions(self, style: str) -> list[dict[str, object]]:
        """See `definitions`."""
        return definitions(style, self._cfg.max_results)

    def stats(self) -> ToolStats:
        return self._counters.snapshot()

    async def call(self, name: str, arguments: object) -> str:
        """One tool call by name: the observation as compact JSON. An unknown name is "tool not available"."""
        if name == "search":
            return _compact(await self._search(arguments))
        if name == "read":
            return _compact(await self._read(arguments))
        return _compact(_not_available())

    async def search(self, query: str) -> Observation:
        return await self._search({"query": query})

    async def read(self, url: str) -> Observation:
        return await self._read({"url": url})

    async def _search(self, arguments: object) -> Observation:
        cfg = self._cfg
        async with self._lock:
            admitted = _admit_search(cfg, self._counters, arguments)
        if not isinstance(admitted, _Admitted):
            return admitted
        try:
            result = await self._client.search(
                admitted.value,
                view="merged",
                max_results=cfg.max_results,
                as_of=cfg.as_of,
                rollout=cfg.rollout_wire(),
            )
        except JevlinError as exc:
            text = _observed_error(exc)
            if text is None:
                raise
            return _search_failed(admitted, text)
        obs, after, excluded = _search_observation(cfg, admitted, result, self._client._client)
        _count_drops(self._counters, after, excluded)  # no await since the result: nothing else runs in between
        return obs

    async def _read(self, arguments: object) -> Observation:
        cfg = self._cfg
        async with self._lock:
            admitted = _admit_read(cfg, self._counters, arguments, self._client._client)
        if not isinstance(admitted, _Admitted):
            return admitted
        try:
            result = await self._client.fetch(
                [admitted.value], max_chars=cfg.fetch_chars(), as_of=cfg.as_of, rollout=cfg.rollout_wire()
            )
        except JevlinError as exc:
            text = _observed_error(exc)
            if text is None:
                raise
            return _read_failed(admitted, text, self._client._client)
        obs, after, excluded = _read_observation(cfg, admitted, result, self._client._client)
        _count_drops(self._counters, after, excluded)  # no await since the result: nothing else runs in between
        return obs
