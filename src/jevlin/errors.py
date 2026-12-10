"""Exceptions.

The text of every exception is built only from the class name, a status, a machine code, a request id, a
field name and the numbers a class carries (waits, ceilings). It never holds server message text, a body, a
header, a URL query or a key.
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
    """Base class. `status`, `code` and `request_id` are None when the service did not give one."""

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

    def __init__(self, reason: str | None = None) -> None:
        self.reason = reason if reason in ("timeout", "connection failed", "tls failed", "request failed") else None
        super().__init__("no http response")


class SnapshotGuardError(JevlinError):
    """The cutoff guard refused a request or a response."""


class UnexpectedResponse(JevlinError):
    """A response this client does not understand (shape, status, redirect, size)."""
