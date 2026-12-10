"""Typed results. `from_wire` is the one place that reads untyped JSON."""
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType

from .errors import UnexpectedResponse
from .evidence import DateEvidence, parse_date_evidence
from .timeutil import parse_instant, parse_published

TAG_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
SOURCE_ID_RE = re.compile(r"s_[0-9a-f]{32}")
_ROLLOUT_KEYS = ("question_id", "group_id", "rollout_id")


def validate_rollout(value: object) -> dict[str, str]:
    """`{"question_id", "rollout_id"[, "group_id"]}`, each 1-128 of [A-Za-z0-9._:-].
    Anything else is a ValueError; the messages name a field and never its value."""
    if not isinstance(value, Mapping):
        raise ValueError("rollout must be a mapping")
    out: dict[str, str] = {}
    for key in value:
        if key not in _ROLLOUT_KEYS:
            raise ValueError("rollout has a field other than question_id, group_id, rollout_id")
    for key in _ROLLOUT_KEYS:
        if key not in value:
            if key == "group_id":
                continue
            raise ValueError(f"rollout needs {key}")
        v = value[key]
        if not isinstance(v, str) or not TAG_RE.fullmatch(v):
            raise ValueError(f"rollout {key} must be 1-128 of [A-Za-z0-9._:-]")
        out[key] = v
    return out


def _str_or_none(v: object) -> str | None:
    return v if isinstance(v, str) else None


def _str(v: object) -> str:
    return v if isinstance(v, str) else ""


def _int_or_none(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


@dataclass(frozen=True, slots=True)
class Citation:
    url: str
    title: str
    snippet: str
    published: datetime | None
    date_evidence: DateEvidence | None

    @classmethod
    def from_wire(cls, wire: object, *, request_id: str | None = None) -> "Citation":
        if not isinstance(wire, dict) or not isinstance(wire.get("url"), str):
            raise UnexpectedResponse("a citation has no url", status=200, request_id=request_id)
        return cls(
            url=wire["url"],
            title=_str(wire.get("title")),
            snippet=_str(wire.get("snippet")),
            published=parse_published(wire.get("published")),
            date_evidence=parse_date_evidence(wire.get("date_evidence"), request_id=request_id),
        )


@dataclass(frozen=True, slots=True)
class MergedPage:
    url: str
    title: str
    snippet: str
    published: datetime | None
    date_evidence: DateEvidence | None
    canonical_url: str | None
    source_id: str | None

    @classmethod
    def from_wire(cls, wire: object, *, request_id: str | None = None) -> "MergedPage":
        if not isinstance(wire, dict) or not isinstance(wire.get("url"), str):
            raise UnexpectedResponse("a merged entry has no url", status=200, request_id=request_id)
        excerpts = wire.get("excerpts")
        snippet = excerpts[0] if isinstance(excerpts, list) and excerpts and isinstance(excerpts[0], str) else ""
        return cls(
            url=wire["url"],
            title=_str(wire.get("title")),
            snippet=snippet,
            published=parse_published(wire.get("published")),
            date_evidence=parse_date_evidence(wire.get("date_evidence"), request_id=request_id),
            canonical_url=_str_or_none(wire.get("canonical_url")),
            source_id=_str_or_none(wire.get("source_id")),
        )


@dataclass(frozen=True, slots=True)
class Candidate:
    provider: str
    kind: str
    status: str
    citations: tuple[Citation, ...]
    answer: str | None

    @classmethod
    def from_wire(cls, wire: object, *, request_id: str | None = None) -> "Candidate":
        if not isinstance(wire, dict) or not isinstance(wire.get("provider"), str):
            raise UnexpectedResponse("a candidate has no provider", status=200, request_id=request_id)
        cits = wire.get("citations")
        if cits is None:
            cits = []
        if not isinstance(cits, list):
            raise UnexpectedResponse("citations is not a list", status=200, request_id=request_id)
        return cls(
            provider=wire["provider"],
            kind=_str(wire.get("kind")),
            status=_str(wire.get("status")),
            citations=tuple(Citation.from_wire(c, request_id=request_id) for c in cits),
            answer=_str_or_none(wire.get("answer")),
        )


@dataclass(frozen=True, slots=True)
class AsOfCounts:
    """`filters_applied.as_of`. None means the service did not send it."""

    cutoff: datetime | None
    source: str | None
    dropped: int | None
    dropped_undated: int | None
    published_before: int | None
    same_day: int | None
    undated: int | None

    @classmethod
    def from_wire(cls, wire: object) -> "AsOfCounts | None":
        if not isinstance(wire, dict):
            return None
        return cls(
            cutoff=parse_instant(wire.get("cutoff")),
            source=_str_or_none(wire.get("source")),
            dropped=_int_or_none(wire.get("dropped")),
            dropped_undated=_int_or_none(wire.get("dropped_undated")),
            published_before=_int_or_none(wire.get("published_before")),
            same_day=_int_or_none(wire.get("same_day")),
            undated=_int_or_none(wire.get("undated")),
        )


@dataclass(frozen=True, slots=True)
class Usage:
    cost_micros: int | None
    cache_hit: bool | None
    latency_ms: int | None

    @classmethod
    def from_wire(cls, wire: object) -> "Usage | None":
        if not isinstance(wire, dict):
            return None
        hit = wire.get("cache_hit")
        return cls(
            cost_micros=_int_or_none(wire.get("cost_micros")),
            cache_hit=hit if isinstance(hit, bool) else None,
            latency_ms=_int_or_none(wire.get("latency_ms")),
        )


def _list(wire: Mapping[str, object], key: str, request_id: str | None) -> list[object]:
    v = wire.get(key)
    if v is None:
        return []
    if not isinstance(v, list):
        raise UnexpectedResponse(f"{key} is not a list", status=200, request_id=request_id)
    return v


@dataclass(frozen=True, slots=True)
class SearchResult:
    request_id: str | None
    as_of: datetime | None
    candidates: tuple[Candidate, ...]
    merged: tuple[MergedPage, ...]
    filters_applied: AsOfCounts | None
    usage: Usage | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "SearchResult":
        fa = wire.get("filters_applied")
        counts = AsOfCounts.from_wire(fa.get("as_of")) if isinstance(fa, dict) else None
        return cls(
            request_id=request_id,
            as_of=parse_instant(wire.get("as_of")),
            candidates=tuple(Candidate.from_wire(c, request_id=request_id) for c in _list(wire, "candidates", request_id)),
            merged=tuple(MergedPage.from_wire(m, request_id=request_id) for m in _list(wire, "merged", request_id)),
            filters_applied=counts,
            usage=Usage.from_wire(wire.get("usage")),
            raw=MappingProxyType(dict(wire)),
        )


@dataclass(frozen=True, slots=True)
class FetchedPage:
    """`status` stays a plain string: the service may add new values."""

    url: str | None
    source_id: str | None
    status: str
    provider: str | None
    title: str | None
    text: str | None
    offset: int | None
    next_offset: int | None
    content_length: int | None
    reason: str | None

    @classmethod
    def from_wire(cls, wire: object, *, request_id: str | None = None) -> "FetchedPage":
        if not isinstance(wire, dict) or not isinstance(wire.get("status"), str):
            raise UnexpectedResponse("a page has no status", status=200, request_id=request_id)
        return cls(
            url=_str_or_none(wire.get("url")),
            source_id=_str_or_none(wire.get("source_id")),
            status=wire["status"],
            provider=_str_or_none(wire.get("provider")),
            title=_str_or_none(wire.get("title")),
            text=_str_or_none(wire.get("content")),
            offset=_int_or_none(wire.get("offset")),
            next_offset=_int_or_none(wire.get("next_offset")),
            content_length=_int_or_none(wire.get("content_length")),
            reason=_str_or_none(wire.get("reason")),
        )


@dataclass(frozen=True, slots=True)
class FetchResult:
    request_id: str | None
    as_of: datetime | None
    pages: tuple[FetchedPage, ...]
    usage: Usage | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "FetchResult":
        if not isinstance(wire.get("pages"), list):
            raise UnexpectedResponse("pages is not a list", status=200, request_id=request_id)
        return cls(
            request_id=request_id,
            as_of=parse_instant(wire.get("as_of")),
            pages=tuple(FetchedPage.from_wire(p, request_id=request_id) for p in _list(wire, "pages", request_id)),
            usage=Usage.from_wire(wire.get("usage")),
            raw=MappingProxyType(dict(wire)),
        )


@dataclass(frozen=True, slots=True)
class CallRecord:
    """What the client tells a gate after each HTTP attempt. `http_status` is None when no response arrived."""

    kind: str
    http_status: int | None
    attempt: int
    request_id: str | None
    cost_micros: int | None
    cache_hit: bool | None
