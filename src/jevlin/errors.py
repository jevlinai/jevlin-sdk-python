"""Exceptions.

The text of every exception is built only from the class name, a status, a machine code, a request id, a
field name and the ids and numbers a class carries (waits, ceilings, a run key's id, counts). It never holds server
message text, a body, a header, a URL query or a key.

One tested exception: a call may name service codes whose message it keeps (`Client._send(keep_message=...)`;
only a run-key mint does, for `run_key_not_revoked`). The raised error then carries that message, redacted, in
`.message`, which is never part of its `str` or `repr`.
"""
import re

_CODE_RE = re.compile(r"[A-Za-z0-9_]{1,64}")
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def clean_code(value: object) -> str | None:
    """The service's machine code if it has the expected shape, else None."""
    if isinstance(value, str) and _CODE_RE.fullmatch(value):
        return value
    return None


def clean_request_id(value: object) -> str | None:
    """A request id if it has the expected shape, else None."""
    if isinstance(value, str) and _REQUEST_ID_RE.fullmatch(value):
        return value
    return None


def _num(x: float) -> str:
    return format(x, "g")


class JevlinError(Exception):
    """Base class. `status`, `code` and `request_id` are None when the service did not give one.

    `message` is None, except on an error whose code the call asked to keep: then it is the service's message
    text with every `sr-` token redacted, the client's key removed, control characters dropped, and at most 300
    characters. It is a separate attribute, never part of `str` or `repr`.
    """

    def __init__(
        self,
        message: str = "",
        *,
        status: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.detail = message
        self.status = status
        self.code = clean_code(code)
        self.request_id = clean_request_id(request_id)
        self.message: str | None = None
        parts = [type(self).__name__]
        if message:
            parts.append(message)
        if status is not None:
            parts.append(f"status={status}")
        if self.code is not None:
            parts.append(f"code={self.code}")
        if self.request_id is not None:
            parts.append(f"request_id={self.request_id}")
        super().__init__(" ".join(parts))


class ConfigError(JevlinError, ValueError):
    """A key file, an environment variable or an argument is not usable."""


class AuthError(JevlinError):
    """401, 402 or 403."""


class RequestRefused(JevlinError):
    """A 4xx other than 401, 402, 403 and 429: the request was refused."""


class RateLimited(JevlinError):
    """A 429 that was not retried (or the base of the two classes below)."""

    def __init__(
        self,
        message: str = "",
        *,
        retry_after_s: float | None = None,
        status: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.retry_after_s = retry_after_s
        if retry_after_s is not None:
            message = f"{message} retry_after_s={_num(retry_after_s)}".strip()
        super().__init__(message, status=status, code=code, request_id=request_id)


class RetryAfterTooLong(RateLimited):
    """A valid Retry-After above the policy's ceiling. Nothing was slept."""

    def __init__(
        self,
        retry_after_s: float,
        ceiling_s: float,
        *,
        status: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.ceiling_s = ceiling_s
        super().__init__(
            f"ceiling_s={_num(ceiling_s)}",
            retry_after_s=retry_after_s,
            status=status,
            code=code,
            request_id=request_id,
        )


class RateLimitExhausted(RateLimited):
    """The next wait would pass the policy's total wait for one call. Nothing more was slept."""

    def __init__(
        self,
        waited_s: float,
        *,
        retry_after_s: float | None = None,
        status: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self.waited_s = waited_s
        super().__init__(
            f"waited_s={_num(waited_s)}",
            retry_after_s=retry_after_s,
            status=status,
            code=code,
            request_id=request_id,
        )


class ServerError(JevlinError):
    """A 5xx again after the one retry."""


class TransportError(JevlinError):
    """No HTTP response arrived. The request may have been served and charged, so it is never retried.

    `reason` is one of four fixed short texts from the transport (`timeout`, `connection failed`, `tls failed`,
    `request failed`), or None.
    """

    def __init__(self, reason: str | None = None, *, note: str | None = None) -> None:
        self.reason = reason if reason in ("timeout", "connection failed", "tls failed", "request failed") else None
        # `note` is a fixed text of this package (a run-key mint says what no response means for it)
        super().__init__("no http response" if not note else f"no http response; {note}")


class SnapshotGuardError(JevlinError):
    """The cutoff guard refused a request or a response."""


class UnexpectedResponse(JevlinError):
    """A response this client does not understand (shape, status, redirect, size)."""


class RunKeyWriteError(JevlinError):
    """A run key was minted but its secret could not be delivered (the `secret_file` write failed, or the 201
    held no usable key: `sr-` and at least 16 more printable ASCII characters). The client sent one `DELETE` for
    it: `revoked` says whether the service confirmed it. When `revoked` is False, revoke `run_key_id` yourself
    (`client.run_keys.revoke`). The text holds the id only."""

    def __init__(self, run_key_id: str, revoked: bool) -> None:
        self.run_key_id = run_key_id
        self.revoked = revoked
        super().__init__(
            f"a minted key's secret could not be delivered; run_key_id={run_key_id} revoked={str(revoked).lower()}"
        )


class RunKeyMismatch(JevlinError):
    """A mint's 201 described a key other than the one asked for: `field` names the first field that differs
    (`as_of`, `expires_at`, `budget.searches`, `budget.reads`, `budget.spend_micros`, `scopes` or `group_id`).
    Nothing was written to `secret_file` and no secret is returned; the client sent one `DELETE` for the key,
    and `revoked` says whether the service confirmed it. When `revoked` is False, revoke `run_key_id` yourself.
    The text holds the id and the field's name only, never a value."""

    def __init__(self, run_key_id: str, revoked: bool, field: str) -> None:
        self.run_key_id = run_key_id
        self.revoked = revoked
        self.field = field
        super().__init__(
            f"a minted key does not match the request; run_key_id={run_key_id} field={field} "
            f"revoked={str(revoked).lower()}"
        )


class RunKeyNotRevoked(ServerError):
    """A mint answered `500 run_key_not_revoked`: the service stored a key, could not load it, and could not
    revoke it. Its secret was never shown, but it holds a live slot. The service's message names the key's id;
    it is in `.message` (redacted, see JevlinError), never in `str`. Revoke that id, then mint again."""

    def __init__(
        self,
        *,
        message: str | None,
        status: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(
            "a minted key could not be loaded or revoked: revoke the id in .message, then mint again",
            status=status,
            code=code,
            request_id=request_id,
        )
        self.message = message


class CallCapReached(JevlinError):
    """A `RunBudget` cap on calls: one more `kind` call could pass `cap`. `used` counts the calls counted so far
    and those in flight. Nothing was sent."""

    def __init__(self, kind: str, used: int, cap: int) -> None:
        self.kind = kind
        self.used = used
        self.cap = cap
        super().__init__(f"kind={kind} used={used} cap={cap}")


class SpendCapReached(JevlinError):
    """A `RunBudget` spend cap: `spent_micros` (charged so far, plus what calls in flight hold) and the next
    call's worst case `worst_micros` would pass `cap_micros`. Nothing was sent."""

    def __init__(self, spent_micros: int, worst_micros: int, cap_micros: int) -> None:
        self.spent_micros = spent_micros
        self.worst_micros = worst_micros
        self.cap_micros = cap_micros
        super().__init__(f"spent_micros={spent_micros} worst_micros={worst_micros} cap_micros={cap_micros}")
