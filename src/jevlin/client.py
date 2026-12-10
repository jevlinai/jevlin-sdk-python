"""The client: search, page reads, dated search under a cutoff guard, retries that honour Retry-After."""
import contextlib
import datetime as dt
import json
import logging
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from ._version import __version__
from .errors import (
    AuthError,
    RateLimitExhausted,
    RateLimited,
    RequestRefused,
    RetryAfterTooLong,
    ServerError,
    TransportError,
    UnexpectedResponse,
    clean_code,
    clean_request_id,
)
from .guard import FETCH_PATH, SEARCH_PATH, DatedGuard
from .keys import KeySource, Secret
from .retry import RetryPolicy, _finite, parse_retry_after
from .timeutil import fmt_z, parse_cutoff
from .transport import MAX_TIMEOUT_S, HttpResponse, Transport, UrllibTransport
from .types import SOURCE_ID_RE, CallRecord, FetchResult, SearchResult, validate_rollout

log = logging.getLogger("jevlin")

DEFAULT_BASE_URL = "https://api.jevlin.ai"
"""The hosted Jevlin API: the base URL `Client()` uses when none is given."""
KNOWN_BASE_URLS = (DEFAULT_BASE_URL,)
# the statuses a call may retry: 429 (honouring Retry-After) and, once per call, a 5xx
DEFAULT_RETRY_STATUSES: frozenset[int] = frozenset({429}) | frozenset(range(500, 600))
_KNOWN_HOSTS = ("api.jevlin.ai",)
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
_BUCKET_BY_PATH = {SEARCH_PATH: "search", FETCH_PATH: "read"}
_TIERS = ("fast", "balanced", "max")


class Limiter(Protocol):
    """Any object with `slot(bucket)` as a context manager. The client holds a slot around the transport call
    only, never while it sleeps."""

    def slot(self, bucket: str) -> contextlib.AbstractContextManager[None]: ...


class Gate(Protocol):
    """`before(kind)` runs before each HTTP attempt (it may raise to stop the call: nothing is sent and `after`
    is not called); `after(record)` runs after each attempt, in a `finally`."""

    def before(self, kind: str) -> None: ...

    def after(self, record: CallRecord) -> None: ...


class _NullLimiter:
    def slot(self, bucket: str) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()


@dataclass(frozen=True)
class Reply:
    """A 200 answer: the parsed JSON object, the request id, the lowercased response headers."""

    body: dict[str, object]
    request_id: str | None
    status: int
    headers: Mapping[str, str]


def check_base_url(base_url: str, *, allow_custom_base_url: bool, allow_loopback: bool) -> str:
    """The base URL without a trailing slash. Raises ValueError (the message never echoes the URL)."""
    if not isinstance(base_url, str) or not base_url or any(ord(c) <= 0x20 or ord(c) >= 0x7F for c in base_url):
        raise ValueError("base_url must be a printable ASCII URL")
    if "?" in base_url or "#" in base_url or "\\" in base_url:
        raise ValueError("base_url must have no query or fragment")
    try:
        parts = urllib.parse.urlsplit(base_url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise ValueError("base_url cannot be parsed") from None
    if "@" in parts.netloc:
        raise ValueError("base_url must have no userinfo")
    if not host or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("base_url must be a scheme and host only")
    base = f"{parts.scheme}://{parts.netloc.lower()}"
    if parts.scheme == "https":
        if host in _KNOWN_HOSTS and port is None:
            return base
        if allow_custom_base_url:
            return base
        raise ValueError("base_url is not a known Jevlin service (pass allow_custom_base_url=True for another https host)")
    if parts.scheme == "http" and host in _LOOPBACK_HOSTS and port is not None and 1 <= port <= 65535:
        if allow_loopback:
            return base
        raise ValueError("a loopback http base_url needs allow_loopback=True")
    raise ValueError("base_url must be an https URL")


def _json_object(data: bytes) -> dict[str, object] | None:
    def reject(_: str) -> object:
        raise ValueError("not a JSON number")

    try:
        parsed: object = json.loads(data.decode("utf-8"), parse_constant=reject)
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, dict) else None


REDACTED = "<redacted>"
MIN_SCRUBBED_KEY_LENGTH = 16


_GUARD_FIELDS = frozenset({"published", "date_evidence", "as_of", "cutoff"})


class _Collision(Exception):
    """Two object keys of one object became equal once the key was removed."""


def _scrub(value: object, key: str, field: str | None, hits: list[str]) -> object:
    """`value` with every occurrence of `key` inside a string (object keys included) replaced by `<redacted>`.
    A replacement inside a value held under a name the dated guard reads is noted in `hits`. Two object keys that
    become equal raise `_Collision`."""
    if isinstance(value, str):
        if key not in value:
            return value
        if field in _GUARD_FIELDS:
            hits.append(field if field is not None else "")
        return value.replace(key, REDACTED)
    if isinstance(value, dict):
        out: dict[object, object] = {}
        for k, v in value.items():
            new_key = k.replace(key, REDACTED) if isinstance(k, str) else k
            if new_key in out:
                raise _Collision
            out[new_key] = _scrub(v, key, k if isinstance(k, str) else None, hits)
        return out
    if isinstance(value, list):
        return [_scrub(v, key, field, hits) for v in value]
    return value


def _header(headers: Mapping[str, str], name: str) -> str | None:
    return headers.get(name)


_Keep = Callable[[str | None], str | None]


def _request_id(parsed: Mapping[str, object] | None, headers: Mapping[str, str], keep: _Keep) -> str | None:
    """The body's request_id, else the header's; each well-shaped and passed through `keep` (which drops an
    echoed key)."""
    found = keep(clean_request_id(parsed.get("request_id"))) if parsed is not None else None
    return found if found is not None else keep(clean_request_id(headers.get("x-request-id")))


def _usage(parsed: Mapping[str, object] | None) -> Mapping[str, object]:
    usage = parsed.get("usage") if parsed is not None else None
    return usage if isinstance(usage, dict) else {}


def _record(
    bucket: str, attempt: int, resp: HttpResponse | None, parsed: dict[str, object] | None, keep: _Keep
) -> CallRecord:
    if resp is None or resp.status is None:
        return CallRecord(bucket, None, attempt, None, None, None)
    headers = {k.lower(): v for k, v in resp.headers.items()}
    cost: int | None = None
    hit: bool | None = None
    if resp.status == 200 and parsed is not None:
        usage = _usage(parsed)
        micros = usage.get("cost_micros")
        cost = micros if isinstance(micros, int) and not isinstance(micros, bool) and micros >= 0 else None
        hit = usage.get("cache_hit") is True
    return CallRecord(bucket, resp.status, attempt, _request_id(parsed, headers, keep), cost, hit)


def _valid_page(page: object) -> dict[str, str]:
    if not isinstance(page, str):
        raise ValueError("each page must be a string")
    if SOURCE_ID_RE.fullmatch(page):
        return {"source_id": page}
    if page.startswith(("https://", "http://")):
        if any(ord(c) <= 0x20 or ord(c) >= 0x7F for c in page):
            raise ValueError("a page url must be printable ASCII with no spaces")
        try:
            parts = urllib.parse.urlsplit(page)
            ok = bool(parts.hostname) and "@" not in parts.netloc
        except ValueError:
            ok = False
        if ok:
            return {"url": page}
    raise ValueError("each page is a source id (s_ and 32 hex digits) or an http(s) URL")


def _positive_int(name: str, value: object, low: int, high: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        raise ValueError(f"{name} is out of range")
    return value


class Client:
    """A synchronous Jevlin client.

    `base_url` defaults to `DEFAULT_BASE_URL`. `key` is a Secret from `KeySource`; a literal string is refused.
    With `key=None` the key is read once, here, from the `JEVLIN_API_KEY` environment variable
    (`KeySource.from_env`); a missing or unusable variable is a `ConfigError`, which never names the value.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        key: Secret | None = None,
        *,
        transport: Transport | None = None,
        limiter: Limiter | None = None,
        gate: Gate | None = None,
        sleep: Callable[[float], None] = time.sleep,
        timeout_s: float = 90,
        retry: RetryPolicy | None = None,
        pinned_as_of: dt.datetime | str | None = None,
        allow_custom_base_url: bool = False,
        allow_loopback: bool = False,
    ) -> None:
        if key is None:
            key = KeySource.from_env("JEVLIN_API_KEY")
        if not isinstance(key, Secret):
            del key  # a key passed as a str stays out of the raising frame
            raise ValueError("key must be a Secret (see KeySource.from_file and KeySource.from_env)")
        self._base_url = check_base_url(
            base_url, allow_custom_base_url=allow_custom_base_url, allow_loopback=allow_loopback
        )
        timeout = _finite("timeout_s", timeout_s)  # a bool, NaN, an infinity or a huge int: ValueError
        if not 0 < timeout <= MAX_TIMEOUT_S:
            raise ValueError("timeout_s must be above 0 and at most 3600")
        self._key = key
        self.transport: Transport = transport if transport is not None else UrllibTransport(allow_loopback=allow_loopback)
        self._limiter: Limiter = limiter if limiter is not None else _NullLimiter()
        self._gate = gate
        self._sleep_fn = sleep
        self._timeout_s = timeout
        self._retry = retry if retry is not None else RetryPolicy()
        self._pinned_as_of = None if pinned_as_of is None else parse_cutoff(pinned_as_of, "pinned_as_of")

    def __repr__(self) -> str:
        # also for a Client whose __init__ raised early: Python 3.11's capture_locals does not catch a failing repr
        return f"Client(base_url={getattr(self, '_base_url', None)!r}, key=<redacted>)"

    # ------------------------------------------------------------------ public calls

    def search(
        self,
        query: str,
        *,
        as_of: dt.datetime | str | None = None,
        undated: str | None = None,
        tier: str | None = None,
        providers: Sequence[str] | None = None,
        max_results: int | None = None,
        rollout: Mapping[str, str] | None = None,
        view: str | None = None,
        guard: DatedGuard | None = None,
    ) -> SearchResult:
        if not isinstance(query, str) or not query.strip() or len(query.encode("utf-8")) > 4096:
            raise ValueError("query must be a non-empty string of at most 4096 bytes")
        effective, body_as_of = self._dated(as_of, guard)
        body: dict[str, object] = {"query": query}
        if body_as_of is not None:
            body["as_of"] = body_as_of
        if undated is not None:
            if undated not in ("keep", "drop"):
                raise ValueError("undated is keep or drop")
            if effective is None:
                raise ValueError("undated needs as_of, a guard or pinned_as_of")
            body["undated"] = undated
        if tier is not None:
            if tier not in _TIERS:
                raise ValueError("tier is fast, balanced or max")
            body["tier"] = tier
        if providers is not None:
            if isinstance(providers, str) or not providers or not all(isinstance(p, str) and p for p in providers):
                raise ValueError("providers is a non-empty list of names")
            body["providers"] = list(providers)
        if max_results is not None:
            body["max_results"] = _positive_int("max_results", max_results, 0)
        if rollout is not None:
            body["rollout"] = validate_rollout(rollout)
        if view is not None:
            if view != "merged":
                raise ValueError('view is "merged"')
            body["view"] = view
        reply = self._send("POST", SEARCH_PATH, body, guard=effective)
        return SearchResult.from_wire(reply.body, request_id=reply.request_id)

    def fetch(
        self,
        pages: Sequence[str],
        *,
        as_of: dt.datetime | str | None = None,
        max_chars: int | None = None,
        offset: int | None = None,
        rollout: Mapping[str, str] | None = None,
        guard: DatedGuard | None = None,
    ) -> FetchResult:
        if isinstance(pages, str) or not isinstance(pages, (list, tuple)):
            raise ValueError("pages is a list of 1 to 5 strings")
        if not all(isinstance(p, str) for p in pages):  # before anything hashes them: a dict page is a ValueError
            raise ValueError("each page must be a string")
        if not 1 <= len(pages) <= 5:
            raise ValueError("pages is a list of 1 to 5 strings")
        if len(set(pages)) != len(pages):
            raise ValueError("pages must not repeat")
        wire_pages = [_valid_page(p) for p in pages]
        effective, body_as_of = self._dated(as_of, guard)
        body: dict[str, object] = {"pages": wire_pages}
        if body_as_of is not None:
            body["as_of"] = body_as_of
        if max_chars is not None:
            body["max_chars"] = _positive_int("max_chars", max_chars, 1000, 50000)
        if offset is not None:
            body["offset"] = _positive_int("offset", offset, 0)
        if rollout is not None:
            body["rollout"] = validate_rollout(rollout)
        reply = self._send("POST", FETCH_PATH, body, guard=effective)
        return FetchResult.from_wire(reply.body, request_id=reply.request_id)

    # ------------------------------------------------------------------ guard selection

    def _dated(self, as_of: dt.datetime | str | None, guard: DatedGuard | None) -> tuple[DatedGuard | None, str | None]:
        """The guard in force for a call and the `as_of` text its body carries (None: no `as_of` field).

        A call with an `as_of` is always checked: by the caller's guard, else by one built for the call. With a
        guard and no `as_of`, the body carries the guard's cutoff, unless this client was built with
        `pinned_as_of` (the key itself carries the cutoff): a caller's `DatedGuard(pinned=True)` alone never
        sends a dated call without `as_of`. On a pinned client, a caller's guard and an explicit `as_of` must be at
        the pinned cutoff (a caller's guard keeps its provider limits); anything else is a ValueError, before
        anything is sent."""
        if guard is not None and not isinstance(guard, DatedGuard):
            raise ValueError("guard must be a DatedGuard")
        cutoff = None if as_of is None else parse_cutoff(as_of)
        if self._pinned_as_of is not None:
            if guard is not None and guard.cutoff != self._pinned_as_of:
                raise ValueError("guard must be at this client's pinned_as_of")
            if cutoff is not None and cutoff != self._pinned_as_of:
                raise ValueError("as_of must be this client's pinned_as_of")
        if guard is not None:
            effective: DatedGuard | None = guard
        elif self._pinned_as_of is not None:
            effective = DatedGuard(self._pinned_as_of, pinned=True)
        elif cutoff is not None:
            effective = DatedGuard(cutoff)
        else:
            effective = None
        if cutoff is not None:
            return effective, fmt_z(cutoff)
        if effective is not None and self._pinned_as_of is None:
            return effective, fmt_z(effective.cutoff)
        return effective, None

    # ------------------------------------------------------------------ the retry loop

    def _headers(self, has_body: bool) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._key.reveal()}",
            "Accept": "application/json",
            "User-Agent": f"jevlin-python/{__version__}",
        }
        if has_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _sleep(self, seconds: float) -> None:
        """The one place that sleeps: only a finite value in [base_wait_s, max_retry_after_s]."""
        lo, hi = self._retry.base_wait_s, self._retry.max_retry_after_s
        if not (seconds == seconds and lo <= seconds <= hi):
            raise ValueError("refusing to sleep a value outside the retry policy's range")
        self._sleep_fn(seconds)

    def _send(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None,
        *,
        retry_statuses: frozenset[int] = DEFAULT_RETRY_STATUSES,
        guard: DatedGuard | None = None,
        kind: str | None = None,
    ) -> Reply:
        """One call: the retry loop around the transport. The seam for routes this class does not wrap.

        `retry_statuses` governs every retry: a 429 in it is retried (Retry-After honoured, within the policy), a
        5xx in it is retried once; a 429 or 5xx outside it raises at once (`RateLimited`, `ServerError`) without
        sleeping. Other statuses in the set change nothing. `kind` ("search" or "read") names the limiter bucket
        and gate kind of a route other than search and fetch.

        A search or fetch body with `as_of` and no `guard` gets `DatedGuard(body["as_of"])`. Other routes get no
        default guard (a guard covers only the two dated routes). A
        path with a query, a fragment or a trailing slash is a `ValueError`, before anything is sent.
        """
        if not isinstance(path, str) or "?" in path or "#" in path or path.endswith("/"):
            # the default guard below matches the route exactly: "/v1/search?x=1" or "/v1/search/" would slip past
            raise ValueError("a path has no query, no fragment and no trailing slash")
        bucket = kind if kind is not None else _BUCKET_BY_PATH.get(path)
        if bucket is None or bucket not in ("search", "read"):
            raise ValueError("a call is a search or a read")
        if guard is None and path in _BUCKET_BY_PATH and body is not None and "as_of" in body:
            # the default guard cannot be skipped through this seam: a dated search or read is always checked
            as_of = body["as_of"]
            if not isinstance(as_of, str):
                raise ValueError("as_of in a request body is an RFC 3339 string")
            guard = DatedGuard(as_of)
        payload = None if body is None else json.dumps(body, separators=(",", ":"), allow_nan=False).encode("utf-8")
        url = self._base_url + path
        policy = self._retry
        waited = 0.0
        sleeps = 0
        attempt = 0
        retried_5xx = False
        wait: float | None = None
        while True:
            if wait is not None:
                self._sleep(wait)
                waited += wait
                sleeps += 1
                wait = None
            attempt += 1
            step = policy.step(sleeps + 1)
            if guard is not None:
                guard.check_request(method, path, body)
            if self._gate is not None:
                self._gate.before(bucket)
            resp: HttpResponse | None = None
            parsed: dict[str, object] | None = None
            try:
                with self._limiter.slot(bucket):
                    # the headers are built inline, so no frame of this method ever holds the key
                    resp = self.transport.request(
                        method,
                        url,
                        headers=self._headers(payload is not None),
                        body=payload,
                        timeout_s=self._timeout_s,
                    )
                if resp.status is not None:
                    parsed = self._scrubbed(_json_object(resp.body), guard, resp.status)
            finally:
                if self._gate is not None:
                    self._gate.after(_record(bucket, attempt, resp, parsed, self._unechoed))
            if resp is None:  # not reached: the call above either returned or raised
                raise TransportError(None)
            status = resp.status
            log.debug("%s %s status=%s attempt=%d", method, path, status, attempt)
            if status is None:
                raise TransportError(resp.error)
            if isinstance(status, bool) or not isinstance(status, int):
                raise UnexpectedResponse("status is not an integer")
            rheaders = {k.lower(): v for k, v in resp.headers.items()}
            rid = _request_id(parsed, rheaders, self._unechoed)
            if resp.error is not None:
                # a response arrived but was not kept (over the body cap): its status is in the call record
                detail = "response body too large" if resp.error == "body too large" else "response not read"
                raise UnexpectedResponse(detail, status=status, request_id=rid)
            code = self._unechoed(clean_code(parsed.get("code"))) if parsed is not None and status >= 400 else None
            if status == 200:
                if parsed is None:
                    raise UnexpectedResponse("response is not a JSON object", status=status, request_id=rid)
                if guard is not None:
                    guard.check_response(path, parsed, body if body is not None else {})
                return Reply(parsed, rid, status, rheaders)
            if status < 200 or 200 < status < 300:
                raise UnexpectedResponse("unexpected status", status=status, request_id=rid)
            if 300 <= status < 400:
                raise UnexpectedResponse("redirect not followed", status=status, request_id=rid)
            if status in (401, 402, 403):
                raise AuthError(status=status, code=code, request_id=rid)
            if status == 429:
                v = parse_retry_after(_header(rheaders, "retry-after"))
                if status not in retry_statuses:
                    raise RateLimited(retry_after_s=v, status=status, code=code, request_id=rid)
                self._check_ceiling(v, status, code, rid)
                wait = max(v, step) if v is not None else step
                self._check_total(waited, wait, v, status, code, rid)
                log.debug("%s %s retry wait_s=%g", method, path, wait)
                continue
            if 400 <= status < 500:
                raise RequestRefused(status=status, code=code, request_id=rid)
            if 500 <= status < 600:
                if status not in retry_statuses or retried_5xx:
                    raise ServerError(status=status, code=code, request_id=rid)
                v = parse_retry_after(_header(rheaders, "retry-after"))
                self._check_ceiling(v, status, code, rid)
                wait = max(v, policy.base_wait_s) if v is not None else step
                self._check_total(waited, wait, v, status, code, rid)
                retried_5xx = True
                log.debug("%s %s retry wait_s=%g", method, path, wait)
                continue
            raise UnexpectedResponse("unexpected status", status=status, request_id=rid)

    def _scrubbed(
        self, parsed: dict[str, object] | None, guard: DatedGuard | None, status: int | None
    ) -> dict[str, object] | None:
        """A parsed response with the active key removed from every string in it, before anything reads it (the
        guard, the typed results, `raw`, codes). Applies to keys of at least 16 characters, so a short test key
        does not mangle text; real keys are longer.

        A response is refused (`UnexpectedResponse`, a fixed message) if the key sits in a date field a dated call
        checks, or if removing it makes two keys of one object equal: nothing is returned scrubbed that hides a
        date or drops a value."""
        if parsed is None:
            return None
        key = self._key.reveal()
        if len(key) < MIN_SCRUBBED_KEY_LENGTH:
            return parsed
        hits: list[str] = []
        try:
            out = _scrub(parsed, key, None, hits)
        except RecursionError:
            return None
        except _Collision:
            raise UnexpectedResponse("the response has object keys that are equal once the API key is removed", status=status) from None
        if hits and guard is not None:
            raise UnexpectedResponse("the response echoed the API key in a date field", status=status)
        return out if isinstance(out, dict) else None

    def _unechoed(self, value: str | None) -> str | None:
        """`value`, or None if it holds the key: a server that echoes the key in a request id or an error code
        must not put it into an exception, a call record or a result."""
        return None if value is not None and self._key.reveal() in value else value

    def _check_ceiling(self, v: float | None, status: int, code: str | None, rid: str | None) -> None:
        if v is not None and v > self._retry.max_retry_after_s:
            raise RetryAfterTooLong(v, self._retry.max_retry_after_s, status=status, code=code, request_id=rid)

    def _check_total(
        self, waited: float, wait: float, v: float | None, status: int, code: str | None, rid: str | None
    ) -> None:
        if waited + wait > self._retry.max_total_wait_s:
            raise RateLimitExhausted(waited, retry_after_s=v, status=status, code=code, request_id=rid)
