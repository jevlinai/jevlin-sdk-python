"""Traces and feedback: `client.traces` and `client.feedback`.

These routes spend nothing, so they take no limiter slot, no gate and no date guard. The shapes follow the API's
OpenAPI contract: `/v1/traces` and `/v1/traces/{id}` (GET) and `/v1/feedback` (POST).

No date guard covers them: a trace is the stored answer as it was returned, a live search's included, so do not
hand one to a policy that must not see past a cutoff. The service refuses a pinned run key these routes
(`403 pinned_key_dated_only`).
"""

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .rollouts import _instant, _int, _mapping, _maps, _str_or_none, _strings

if TYPE_CHECKING:
    from .client import Client

TRACES_PATH = "/v1/traces"
FEEDBACK_PATH = "/v1/feedback"
_TRACE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_TRACE_ROUTE = re.compile(f"{TRACES_PATH}/(?:{_TRACE_ID.pattern})")
MAX_FEEDBACK_EVENTS = 64
_EVENT_FIELDS = ("type", "url", "provider")

FeedbackType = Literal[
    "result.fetched",
    "result.cited",
    "result.rejected",
    "query.reformulated",
    "session.abandoned",
    "answer.accepted",
    "judge.agree",
    "judge.disagree",
]
"""The feedback event types the API contract names. The client does not check a type against them: the service
judges."""


def trace_route_methods(path: str) -> tuple[str, ...] | None:
    """The methods a trace or feedback route takes, or None if `path` is not one."""
    if path == FEEDBACK_PATH:
        return ("POST",)
    if path == TRACES_PATH or _TRACE_ROUTE.fullmatch(path):
        return ("GET",)
    return None


def logged_path(path: str) -> str:
    """`path` as it is logged: one trace's route without its id, which is the caller's text."""
    return "/v1/traces/{id}" if _TRACE_ROUTE.fullmatch(path) else path


@dataclass(frozen=True, slots=True)
class TraceSummary:
    """One row of `GET /v1/traces`: what a request was and what it did, not what came back. `query` is None for an
    account that keeps no content, `pending` counts the arms still out, and `as_of` is a dated search's cutoff."""

    trace_id: str
    at: str
    query: str | None
    tier: str
    mode: str
    provider_set: str
    providers: tuple[str, ...]
    chosen: str | None
    statuses: tuple[str, ...]
    cost_micros: int
    latency_ms: int
    cache_hit: bool
    deadline_hit: bool
    pending: int
    contested: bool
    as_of: str | None
    rollout: Mapping[str, object] | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object]) -> "TraceSummary":
        rollout = wire.get("rollout")
        return cls(
            trace_id=_str_or_none(wire.get("trace_id")) or "",
            at=_str_or_none(wire.get("at")) or "",
            query=_str_or_none(wire.get("query")),
            tier=_str_or_none(wire.get("tier")) or "",
            mode=_str_or_none(wire.get("mode")) or "",
            provider_set=_str_or_none(wire.get("provider_set")) or "",
            providers=_strings(wire.get("providers")),
            chosen=_str_or_none(wire.get("chosen")),
            statuses=_strings(wire.get("statuses")),
            cost_micros=_int(wire.get("cost_micros")),
            latency_ms=_int(wire.get("latency_ms")),
            cache_hit=wire.get("cache_hit") is True,
            deadline_hit=wire.get("deadline_hit") is True,
            pending=_int(wire.get("pending")),
            contested=wire.get("contested") is True,
            as_of=_str_or_none(wire.get("as_of")),
            rollout=rollout if isinstance(rollout, dict) else None,
            raw=wire,
        )


@dataclass(frozen=True, slots=True)
class TracePage:
    """One page of `GET /v1/traces`, newest first. `next_before` is the `before` of the next page, empty on the
    last; `window` is the retention the service says it offers, as sent."""

    traces: tuple[TraceSummary, ...]
    count: int
    next_before: str
    window: Mapping[str, object]
    request_id: str | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "TracePage":
        return cls(
            traces=tuple(TraceSummary.from_wire(t) for t in _maps(wire.get("traces"))),
            count=_int(wire.get("count")),
            next_before=_str_or_none(wire.get("next_before")) or "",
            window=_mapping(wire.get("window")),
            request_id=request_id,
            raw=wire,
        )


@dataclass(frozen=True, slots=True)
class Trace:
    """`GET /v1/traces/{id}`. `summary`, `response` and `live_thinking` are the service's objects as sent;
    `live_thinking` is None unless an arm is still out. No date guard has checked `response`."""

    trace_id: str
    stored_at: str | None
    expires_at: str | None
    summary: Mapping[str, object]
    response: Mapping[str, object]
    live_thinking: Mapping[str, object] | None
    request_id: str | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "Trace":
        thinking = wire.get("live_thinking")
        return cls(
            trace_id=_str_or_none(wire.get("trace_id")) or "",
            stored_at=_str_or_none(wire.get("stored_at")),
            expires_at=_str_or_none(wire.get("expires_at")),
            summary=_mapping(wire.get("summary")),
            response=_mapping(wire.get("response")),
            live_thinking=thinking if isinstance(thinking, dict) else None,
            request_id=request_id,
            raw=wire,
        )


@dataclass(frozen=True, slots=True)
class FeedbackEvent:
    """One label on a trace. `url` is required for the `result.*` types."""

    type: FeedbackType
    url: str | None = None
    provider: str | None = None


def _event(value: object) -> dict[str, str]:
    """One event as it is sent. The messages never echo a value."""
    if isinstance(value, FeedbackEvent):
        fields: Mapping[object, object] = {"type": value.type, "url": value.url, "provider": value.provider}
    elif isinstance(value, Mapping):
        fields = value
        if not all(name in _EVENT_FIELDS for name in fields):
            raise ValueError("a feedback event has type, url and provider only")
    else:
        raise ValueError("each event is a FeedbackEvent or a mapping")
    kind = fields.get("type")
    if not isinstance(kind, str) or not kind:
        raise ValueError("a feedback event's type is a non-empty string")
    out = {"type": kind}
    for name in ("url", "provider"):
        text = fields.get(name)
        if text is not None:
            if not isinstance(text, str):
                raise ValueError(f"a feedback event's {name} is a string")
            out[name] = text
    if kind.startswith("result.") and not out.get("url"):
        raise ValueError("a result event needs a url")
    return out


def send_feedback(client: "Client", trace_id: str, events: Sequence[FeedbackEvent | Mapping[str, str | None]]) -> None:
    """`Client.feedback`."""
    if not isinstance(trace_id, str) or not trace_id:
        raise ValueError("trace_id is a non-empty string")
    if isinstance(events, (str, bytes)) or not isinstance(events, Sequence) or not 1 <= len(events) <= MAX_FEEDBACK_EVENTS:
        raise ValueError(f"events is a sequence of 1 to {MAX_FEEDBACK_EVENTS} events")
    body: dict[str, object] = {"trace_id": trace_id, "events": [_event(e) for e in events]}
    # a 429 records nothing, so it is safe to repeat; after a 5xx the labels may be recorded, so it is not
    client._send("POST", FEEDBACK_PATH, body, success=202, retry_statuses=frozenset({429}))


class Traces:
    """`client.traces`: your own stored requests (key scope `read`). Retried like any call; neither spends."""

    __slots__ = ("_client",)

    def __init__(self, client: "Client") -> None:
        self._client = client

    def __repr__(self) -> str:
        return f"Traces({self._client!r})"

    def list(
        self,
        *,
        limit: int | None = None,
        before: dt.datetime | str | None = None,
        since: dt.datetime | str | None = None,
        until: dt.datetime | str | None = None,
    ) -> TracePage:
        """`GET /v1/traces`: one page of summaries, newest first. `limit` is 1 to 200 (the service's default is
        50). `before` is the `next_before` of the page before, or an instant (a string is sent as given). `since`
        and `until` are aware datetimes or RFC 3339 strings in whole seconds."""
        query: dict[str, str] = {}
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
                raise ValueError("limit is an integer from 1 to 200")
            query["limit"] = str(limit)
        if before is not None:
            if isinstance(before, dt.datetime):
                query["before"] = _instant("before", before)
            elif isinstance(before, str) and before:
                query["before"] = before
            else:
                raise ValueError("before is a non-empty string or an aware datetime")
        if since is not None:
            query["since"] = _instant("since", since)
        if until is not None:
            query["until"] = _instant("until", until)
        reply = self._client._send("GET", TRACES_PATH, None, query=query)
        return TracePage.from_wire(reply.body, request_id=reply.request_id)

    def get(self, trace_id: str) -> Trace:
        """`GET /v1/traces/{id}`: one stored trace. `trace_id` is a search's `request_id`.

        The answer is returned as it was stored, a live search's included: no date guard checks it, on a pinned
        client or any other. Do not hand a trace to a policy that must not see past a cutoff."""
        if not isinstance(trace_id, str) or not _TRACE_ID.fullmatch(trace_id):
            raise ValueError("trace_id is 1 to 128 of [A-Za-z0-9_-]")
        reply = self._client._send("GET", f"{TRACES_PATH}/{trace_id}", None)
        return Trace.from_wire(reply.body, request_id=reply.request_id)
