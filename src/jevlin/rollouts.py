"""Rollout outcomes, the rollout summary and export, and managed rollouts: `client.rollouts`.

These routes spend nothing, so they take no limiter slot, no gate and no date guard. The shapes follow the API's
OpenAPI contract: `/v1/rollouts/outcome` (POST, DELETE), `/v1/rollouts/summary` and `/v1/rollouts/export` (GET), and
`/v1/rollouts` (POST, DELETE) for managed rollouts.
"""

import datetime as dt
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, get_args

from .errors import UnexpectedResponse
from .run_keys import _pop_listed_keys
from .timeutil import fmt_z, parse_cutoff
from .types import TAG_RE

if TYPE_CHECKING:
    from .client import Client

ROLLOUTS_PATH = "/v1/rollouts"
OUTCOME_PATH = "/v1/rollouts/outcome"
EXPORT_PATH = "/v1/rollouts/export"
SUMMARY_PATH = "/v1/rollouts/summary"
CONTRACT = "jevlin-env/0"
MAX_OUTCOME_BYTES = 16 * 1024  # answer and outcome, each, as compact JSON
_HANDLE_RE = re.compile(r"rh_[0-9a-f]{32}")
_ROUTES: dict[str, tuple[str, ...]] = {
    ROLLOUTS_PATH: ("POST", "DELETE"),
    OUTCOME_PATH: ("POST", "DELETE"),
    EXPORT_PATH: ("GET",),
    SUMMARY_PATH: ("GET",),
}
_MIN_YEAR, _MAX_YEAR = 1900, 2299


def rollout_route_methods(path: str) -> tuple[str, ...] | None:
    """The methods a rollout route takes, or None if `path` is not one."""
    return _ROUTES.get(path)


def check_extra_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """`Jevlin-Rollout` (an `rh_` handle) and `Jevlin-Tool-Id` (1-128 of [A-Za-z0-9._:-]) are the only headers a
    call may add; anything else is a ValueError. Messages name the header and never its value."""
    if headers is None:
        return {}
    out: dict[str, str] = {}
    for name, value in headers.items():
        if name == "Jevlin-Rollout":
            if not isinstance(value, str) or not _HANDLE_RE.fullmatch(value):
                raise ValueError("Jevlin-Rollout is a rollout handle: rh_ and 32 hex digits")
        elif name == "Jevlin-Tool-Id":
            if not isinstance(value, str) or not TAG_RE.fullmatch(value):
                raise ValueError("Jevlin-Tool-Id must be 1-128 of [A-Za-z0-9._:-]")
        else:
            raise ValueError("a call may add only Jevlin-Rollout and Jevlin-Tool-Id")
        out[name] = value
    return out


def managed_headers(rollout_handle: str | None, tool_id: str | None) -> dict[str, str]:
    """The headers of a managed rollout's call. A tool id without a handle is a ValueError (the service answers
    `400 rollout_handle_required`)."""
    headers: dict[str, str] = {}
    if rollout_handle is not None:
        headers["Jevlin-Rollout"] = rollout_handle
    if tool_id is not None:
        if rollout_handle is None:
            raise ValueError("tool_id needs rollout_handle")
        headers["Jevlin-Tool-Id"] = tool_id
    check_extra_headers(headers)
    return headers


def tool_call_headers(rollout_handle: str | None, tool_id: str | None) -> dict[str, str]:
    """The headers of a managed rollout's search or page read, which takes both or neither."""
    if (rollout_handle is None) != (tool_id is None):
        raise ValueError("rollout_handle and tool_id go together on a search and a page read")
    return managed_headers(rollout_handle, tool_id)


def _id(name: str, value: object) -> str:
    if not isinstance(value, str) or not TAG_RE.fullmatch(value):
        raise ValueError(f"{name} must be 1-128 of [A-Za-z0-9._:-]")
    return value


def _instant(name: str, value: object) -> str:
    return fmt_z(parse_cutoff(value, name))


def _compact(name: str, value: object) -> object:
    try:
        text = json.dumps(value, separators=(",", ":"), allow_nan=False, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        raise ValueError(f"{name} must be JSON") from None
    try:
        size: int | None = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        size = None
    if size is None:  # raised out here, so the error holds none of the text
        raise ValueError(f"{name} holds a lone surrogate")
    if size > MAX_OUTCOME_BYTES:
        raise ValueError(f"{name} is over 16 KiB as compact JSON")
    return value


def _str_or_none(v: object) -> str | None:
    return v if isinstance(v, str) else None


def _int(v: object) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _mapping(v: object) -> Mapping[str, object]:
    return v if isinstance(v, dict) else {}


def _strings(v: object) -> tuple[str, ...]:
    return tuple(x for x in v if isinstance(x, str)) if isinstance(v, list) else ()


def _maps(v: object) -> tuple[Mapping[str, object], ...]:
    return tuple(x for x in v if isinstance(x, dict)) if isinstance(v, list) else ()


@dataclass(frozen=True, slots=True)
class OutcomeStored:
    """`POST /v1/rollouts/outcome` 200. `rollout_handle`, `state` (`"closed"`, or `"closing"` while the close is
    still being recorded) and `record_complete` come with a managed rollout's close, and are None otherwise."""

    stored: bool
    question_id: str
    rollout_id: str
    group_id: str | None
    stored_at: str | None
    expires_at: str | None
    rollout_handle: str | None
    state: str | None
    record_complete: bool | None
    request_id: str | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "OutcomeStored":
        complete = wire.get("record_complete")
        return cls(
            stored=wire.get("stored") is True,
            question_id=_str_or_none(wire.get("question_id")) or "",
            rollout_id=_str_or_none(wire.get("rollout_id")) or "",
            group_id=_str_or_none(wire.get("group_id")),
            stored_at=_str_or_none(wire.get("stored_at")),
            expires_at=_str_or_none(wire.get("expires_at")),
            rollout_handle=_str_or_none(wire.get("rollout_handle")),
            state=_str_or_none(wire.get("state")),
            record_complete=complete if isinstance(complete, bool) else None,
            request_id=request_id,
            raw=wire,
        )


@dataclass(frozen=True, slots=True)
class OutcomesDeleted:
    """`DELETE /v1/rollouts/outcome` 200: how many live outcomes the selector named and removed."""

    deleted: int
    question_id: str | None
    rollout_id: str | None
    group_id: str | None
    request_id: str | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "OutcomesDeleted":
        return cls(
            deleted=_int(wire.get("deleted")),
            question_id=_str_or_none(wire.get("question_id")),
            rollout_id=_str_or_none(wire.get("rollout_id")),
            group_id=_str_or_none(wire.get("group_id")),
            request_id=request_id,
            raw=wire,
        )


SearchProvider = Literal["keenable", "perplexity-search"]
"""The providers a managed rollout's dated searches may be bound to."""


@dataclass(frozen=True, slots=True)
class ManagedRollout:
    """`POST /v1/rollouts`: 201 on a create, 200 on an exact retry (`created` says which)."""

    rollout_handle: str
    contract: str
    question_id: str
    group_id: str | None
    rollout_id: str
    arm: str
    search_provider: str | None
    as_of: str
    max_searches: int
    max_reads: int
    state: str
    created_at: str | None
    tool_deadline_at: str | None
    expires_at: str | None
    created: bool
    request_id: str | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(
        cls, wire: Mapping[str, object], *, created: bool, request_id: str | None = None
    ) -> "ManagedRollout":
        budgets = _mapping(wire.get("budgets"))
        return cls(
            rollout_handle=_str_or_none(wire.get("rollout_handle")) or "",
            contract=_str_or_none(wire.get("contract")) or "",
            question_id=_str_or_none(wire.get("question_id")) or "",
            group_id=_str_or_none(wire.get("group_id")),
            rollout_id=_str_or_none(wire.get("rollout_id")) or "",
            arm=_str_or_none(wire.get("arm")) or "",
            search_provider=_str_or_none(wire.get("search_provider")),
            as_of=_str_or_none(wire.get("as_of")) or "",
            max_searches=_int(budgets.get("max_searches")),
            max_reads=_int(budgets.get("max_reads")),
            state=_str_or_none(wire.get("state")) or "",
            created_at=_str_or_none(wire.get("created_at")),
            tool_deadline_at=_str_or_none(wire.get("tool_deadline_at")),
            expires_at=_str_or_none(wire.get("expires_at")),
            created=created,
            request_id=request_id,
            raw=wire,
        )


@dataclass(frozen=True, slots=True)
class RolloutSummary:
    """`GET /v1/rollouts/summary`. Each row of `rollouts`, `questions` and `groups`, and `totals`, `coverage` and
    `run`, is the service's object as sent (`RolloutCounts` and the ids). With `view="managed"` the rows are the
    managed generations' own. `next_cursor` is empty on the last page."""

    rollouts: tuple[Mapping[str, object], ...]
    questions: tuple[Mapping[str, object], ...]
    groups: tuple[Mapping[str, object], ...]
    totals: Mapping[str, object]
    coverage: Mapping[str, object]
    next_cursor: str
    run: Mapping[str, object] | None
    request_id: str | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "RolloutSummary":
        run = wire.get("run")
        return cls(
            rollouts=_maps(wire.get("rollouts")),
            questions=_maps(wire.get("questions")),
            groups=_maps(wire.get("groups")),
            totals=_mapping(wire.get("totals")),
            coverage=_mapping(wire.get("coverage")),
            next_cursor=_str_or_none(wire.get("next_cursor")) or "",
            run=run if isinstance(run, dict) else None,
            request_id=request_id,
            raw=wire,
        )


@dataclass(frozen=True, slots=True)
class RolloutExportPage:
    """One page of `GET /v1/rollouts/export`. `lines` are the `kind: "rollout"` lines as sent, in order;
    `other_lines` holds any line of a kind this package does not know (read `kind` and skip what you do not
    know). `end` is the `kind: "end"` line (`export` refuses a page that has none; `from_wire` gives None); its
    `error`, if present, means a failure cut the page short: resume from `next_cursor`."""

    lines: tuple[Mapping[str, object], ...]
    other_lines: tuple[Mapping[str, object], ...]
    end: Mapping[str, object] | None
    next_cursor: str
    request_id: str | None

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "RolloutExportPage":
        rollouts: list[Mapping[str, object]] = []
        others: list[Mapping[str, object]] = []
        end: Mapping[str, object] | None = None
        for line in _maps(wire.get("lines")):
            kind = line.get("kind")
            if kind == "rollout":
                rollouts.append(line)
            elif kind == "end":
                end = line
            else:
                others.append(line)
        cursor = _str_or_none(end.get("next_cursor")) if end is not None else None
        return cls(tuple(rollouts), tuple(others), end, cursor or "", request_id)


class Rollouts:
    """`client.rollouts`. Retried like any call; none of these spends anything."""

    __slots__ = ("_client",)

    def __init__(self, client: "Client") -> None:
        self._client = client

    def __repr__(self) -> str:
        return f"Rollouts({self._client!r})"

    def put_outcome(
        self,
        *,
        question_id: str,
        rollout_id: str,
        answer: object,
        outcome: object,
        group_id: str | None = None,
        reward: float | None = None,
        resolved_at: dt.datetime | str | None = None,
        rollout_handle: str | None = None,
        tool_id: str | None = None,
    ) -> OutcomeStored:
        """`POST /v1/rollouts/outcome`: an upsert keyed by (question_id, rollout_id); a later write replaces the
        earlier one whole, so state every field. `answer` and `outcome` are required (any JSON, `None` included,
        each at most 16 KiB as compact JSON). `reward` is a finite number, left out when None. `resolved_at` is
        an aware datetime or RFC 3339 string in whole seconds. With `rollout_handle` the write also closes a
        managed rollout."""
        body: dict[str, object] = {"question_id": _id("question_id", question_id), "rollout_id": _id("rollout_id", rollout_id)}
        if group_id is not None:
            body["group_id"] = _id("group_id", group_id)
        body["answer"] = _compact("answer", answer)
        body["outcome"] = _compact("outcome", outcome)
        if reward is not None:
            if isinstance(reward, bool) or not isinstance(reward, (int, float)) or reward != reward or reward in (float("inf"), float("-inf")):
                raise ValueError("reward must be a finite number")
            body["reward"] = reward
        if resolved_at is not None:
            when = parse_cutoff(resolved_at, "resolved_at")
            if not _MIN_YEAR <= when.year <= _MAX_YEAR:
                raise ValueError("resolved_at must be from 1900 to 2299")
            body["resolved_at"] = fmt_z(when)
        reply = self._client._send(
            "POST", OUTCOME_PATH, body, headers=managed_headers(rollout_handle, tool_id)
        )
        return OutcomeStored.from_wire(reply.body, request_id=reply.request_id)

    def delete_outcomes(
        self, *, question_id: str | None = None, rollout_id: str | None = None, group_id: str | None = None
    ) -> OutcomesDeleted:
        """`DELETE /v1/rollouts/outcome`, your own outcomes only: `question_id` with `rollout_id` (one rollout's),
        `question_id` alone (every rollout of it) or `group_id` alone. Any other combination is a ValueError.
        `deleted` counts what the last attempt removed: after a retry, an earlier attempt may have removed more."""
        if group_id is not None:
            if question_id is not None or rollout_id is not None:
                raise ValueError("group_id is the whole selector")
        elif question_id is None:
            raise ValueError("name question_id (with rollout_id, or alone) or group_id alone")
        query: dict[str, str] = {}
        if question_id is not None:
            query["question_id"] = _id("question_id", question_id)
        if rollout_id is not None:
            query["rollout_id"] = _id("rollout_id", rollout_id)
        if group_id is not None:
            query["group_id"] = _id("group_id", group_id)
        reply = self._client._send("DELETE", OUTCOME_PATH, None, query=query)
        return OutcomesDeleted.from_wire(reply.body, request_id=reply.request_id)

    def summary(
        self,
        *,
        question_id: str | None = None,
        group_id: str | None = None,
        since: dt.datetime | str | None = None,
        until: dt.datetime | str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
        view: str | None = None,
        rollout_handle: str | None = None,
        run_key: str | None = None,
    ) -> RolloutSummary:
        """`GET /v1/rollouts/summary` (key scope `read`): one page of rollouts with their search and page-read
        counts, summed per question, per group and overall. `run_key` is a run key's id: the page is then that
        key's group and the answer gains `run`; it cannot go with `group_id` or `view="managed"`.
        `view="managed"` lists managed rollouts; `rollout_handle` needs it. A `key` field inside `run["key"]`, where a
        run key's secret would be, is dropped."""
        query = _read_query(question_id, group_id, since, until, cursor, limit, view, rollout_handle, max_limit=1000)
        if run_key is not None:
            if group_id is not None or view is not None:
                raise ValueError("run_key does not go with group_id or view")
            if not isinstance(run_key, str) or not run_key:
                raise ValueError("run_key is a run key's id")
            query["run_key"] = run_key
        reply = self._client._send("GET", SUMMARY_PATH, None, query=query)
        request_id = reply.request_id
        run = reply.body.get("run")
        if isinstance(run, dict):
            # as for a run-key listing: a secret under `run.key` is popped, and gone from every string
            listed = _pop_listed_keys([run.get("key")])
            held: list[object] = [reply.body, request_id]
            self._client._scrub_with_own_key(held, listed)
            if held[1] != request_id:
                request_id = None
        return RolloutSummary.from_wire(reply.body, request_id=request_id)

    def export(
        self,
        *,
        question_id: str | None = None,
        group_id: str | None = None,
        rollout_id: str | None = None,
        since: dt.datetime | str | None = None,
        until: dt.datetime | str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
        view: str | None = None,
        rollout_handle: str | None = None,
    ) -> RolloutExportPage:
        """`GET /v1/rollouts/export` (key scope `read`): one page of NDJSON, one `kind: "rollout"` line a
        rollout and a closing `kind: "end"` line. Page with `next_cursor` (empty on the last page). The page is
        read whole into memory and can come near 96 MiB (the default transport reads at most 128 MiB of it, then
        raises `UnexpectedResponse`), within the client's `timeout_s`: keep `limit` small for read-heavy
        rollouts, or export one by `rollout_id`. In memory a page takes several times its size.

        A page with no end line was cut short, and one that failed before its first whole rollout holds nothing: each
        is an `UnexpectedResponse`, never taken for the last page. Ask again from the same cursor, with a smaller
        `limit`. On any other page whose end line has an `error`, the line the failure cut is left out and
        `next_cursor` goes on from it.

        No date guard checks an export: its documents are returned as stored, a live search's included, so do not
        hand them to a policy that must not see past a cutoff."""
        query = _read_query(question_id, group_id, since, until, cursor, limit, view, rollout_handle, max_limit=100)
        if rollout_id is not None:
            query["rollout_id"] = _id("rollout_id", rollout_id)
        reply = self._client._send("GET", EXPORT_PATH, None, query=query, ndjson=True)
        page = RolloutExportPage.from_wire(reply.body, request_id=reply.request_id)
        if page.end is None:
            raise UnexpectedResponse(
                "the export page was cut short (it has no end line): ask again from the same cursor with a smaller limit",
                status=reply.status,
                request_id=reply.request_id,
            )
        if isinstance(page.end.get("error"), Mapping) and not page.lines:
            # its next_cursor is the one it was asked with: empty on a first page, as on the last
            raise UnexpectedResponse(
                "the export page failed before a whole rollout: ask again from the same cursor with a smaller limit",
                status=reply.status,
                request_id=reply.request_id,
            )
        return page

    def create_managed(
        self,
        *,
        question_id: str,
        rollout_id: str,
        arm: str,
        as_of: dt.datetime | str,
        max_searches: int,
        max_reads: int,
        group_id: str | None = None,
        search_provider: SearchProvider | None = None,
    ) -> ManagedRollout:
        """`POST /v1/rollouts`: a managed rollout pinned to `as_of`, held to `max_searches` (0 to 5) and
        `max_reads` (0 to 3). Pass the answer's `rollout_handle` to `search` and `fetch`, each with a `tool_id`, and
        to `put_outcome`, which closes the rollout. An exact retry is the same handle. `created` is False when the
        service answered 200, which a retry inside the client can get for a create that this call made. A
        deployment without managed rollouts answers `403 managed_rollouts_disabled`; an answer with no
        `rollout_handle` is an `UnexpectedResponse`.

        The service takes only this body on a managed search: `query`, `as_of` (the rollout's), `providers`
        (the rollout's `search_provider` alone), `tier="balanced"`, `max_results=10` and `rollout` (its
        `question_id` and `rollout_id`); and on a managed read: one URL, the rollout's `as_of`, `max_chars=6000` and
        `rollout` if you like. Anything else is `400 invalid_request`.

        `search_provider` (`"keenable"` or `"perplexity-search"`) binds the rollout's dated searches to that
        provider. Left out it is not sent and the deployment's default applies; `ManagedRollout.search_provider`
        names the provider the rollout is bound to. A provider the deployment does not offer is
        `400 rollout_search_provider_not_offered`."""
        if search_provider is not None and search_provider not in get_args(SearchProvider):
            raise ValueError('search_provider is "keenable" or "perplexity-search"')
        if not isinstance(arm, str) or not arm:
            raise ValueError("arm is a non-empty string")
        for name, value, high in (("max_searches", max_searches, 5), ("max_reads", max_reads, 3)):
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= high:
                raise ValueError(f"{name} is an integer from 0 to {high}")
        body: dict[str, object] = {
            "contract": CONTRACT,
            "question_id": _id("question_id", question_id),
            "rollout_id": _id("rollout_id", rollout_id),
            "arm": arm,
            "as_of": _instant("as_of", as_of),
            "budgets": {"max_searches": max_searches, "max_reads": max_reads},
        }
        if group_id is not None:
            body["group_id"] = _id("group_id", group_id)
        if search_provider is not None:
            body["search_provider"] = search_provider
        reply = self._client._send("POST", ROLLOUTS_PATH, body, success=201, also_ok=frozenset({200}))
        if not _str_or_none(reply.body.get("rollout_handle")):
            raise UnexpectedResponse(
                "the answer holds no rollout_handle", status=reply.status, request_id=reply.request_id
            )
        return ManagedRollout.from_wire(reply.body, created=reply.status == 201, request_id=reply.request_id)

    def delete_managed(self, rollout_handle: str) -> None:
        """`DELETE /v1/rollouts` with `Jevlin-Rollout`: removes the managed rollout; 204 (again while its
        tombstone remains). After it the handle is `404 rollout_not_found`."""
        self._client._send(
            "DELETE", ROLLOUTS_PATH, None, success=204, headers=managed_headers(rollout_handle, None)
        )


def _read_query(
    question_id: str | None,
    group_id: str | None,
    since: object,
    until: object,
    cursor: str | None,
    limit: int | None,
    view: str | None,
    rollout_handle: str | None,
    *,
    max_limit: int,
) -> dict[str, str]:
    query: dict[str, str] = {}
    if question_id is not None:
        query["question_id"] = _id("question_id", question_id)
    if group_id is not None:
        query["group_id"] = _id("group_id", group_id)
    if since is not None:
        query["since"] = _instant("since", since)
    if until is not None:
        query["until"] = _instant("until", until)
    if cursor is not None:
        if not isinstance(cursor, str) or not cursor:
            raise ValueError("cursor is the next_cursor of the previous page")
        query["cursor"] = cursor
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= max_limit:
            raise ValueError(f"limit is an integer from 1 to {max_limit}")
        query["limit"] = str(limit)
    if view is not None:
        if view != "managed":
            raise ValueError('view is "managed"')
        query["view"] = view
    if rollout_handle is not None:
        if view is None:
            raise ValueError('rollout_handle needs view="managed"')
        if not _HANDLE_RE.fullmatch(rollout_handle):
            raise ValueError("rollout_handle is rh_ and 32 hex digits")
        query["rollout_handle"] = rollout_handle
    return query
