"""Retry-After parsing and the retry policy. This is the only module that reads a Retry-After value."""
import math
import re
from dataclasses import dataclass

_RETRY_AFTER = re.compile(r"[0-9]{1,9}")
MAX_POLICY_S = 86400.0  # one day: inside every platform's sleep, timer and socket limits
_ASCII_WS = " \t\n\r\f\v"


def parse_retry_after(value: str | None) -> float | None:
    """Whole decimal seconds (1 to 9 ASCII digits, surrounding ASCII whitespace allowed), else None.

    None means the header is unusable: missing, empty, nan, inf, a sign, a decimal point, an exponent, a unit,
    an HTTP date, ten or more digits, a non-ASCII digit.
    """
    if not isinstance(value, str):
        return None
    s = value.strip(_ASCII_WS)
    if not _RETRY_AFTER.fullmatch(s):
        return None
    return float(int(s))


def _finite(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be an int or a float")
    try:
        f = float(value)
    except OverflowError:
        raise ValueError(f"{name} must be a finite number") from None
    if not math.isfinite(f):
        raise ValueError(f"{name} must be a finite number")
    return f


def _bounded(name: str, value: object) -> float:
    """A finite number of seconds, at most MAX_POLICY_S, else a ValueError naming the field."""
    f = _finite(name, value)
    if f > MAX_POLICY_S:
        raise ValueError(f"{name} must be at most 86400 s")
    return f


@dataclass(frozen=True)
class RetryPolicy:
    """Waits for 429 and 5xx, in seconds.

    Needs 1 <= base_wait_s <= max_backoff_s <= max_retry_after_s and max_total_wait_s >= 0, and each field at
    most 86,400 s (one day), so every wait stays inside the platform's sleep limit.
    `max_retry_after_s` is the longest single wait honoured (a longer Retry-After raises RetryAfterTooLong);
    `max_total_wait_s` bounds all waits in one call (past it, RateLimitExhausted).
    """

    base_wait_s: float = 2.0
    max_backoff_s: float = 30.0
    max_retry_after_s: float = 300.0
    max_total_wait_s: float = 600.0

    def __post_init__(self) -> None:
        base = _bounded("base_wait_s", self.base_wait_s)
        backoff = _bounded("max_backoff_s", self.max_backoff_s)
        ceiling = _bounded("max_retry_after_s", self.max_retry_after_s)
        total = _bounded("max_total_wait_s", self.max_total_wait_s)
        if not (1.0 <= base <= backoff <= ceiling):
            raise ValueError("need 1 <= base_wait_s <= max_backoff_s <= max_retry_after_s")
        if total < 0.0:
            raise ValueError("max_total_wait_s must be >= 0")
        object.__setattr__(self, "base_wait_s", base)
        object.__setattr__(self, "max_backoff_s", backoff)
        object.__setattr__(self, "max_retry_after_s", ceiling)
        object.__setattr__(self, "max_total_wait_s", total)

    def step(self, n: int) -> float:
        """The back-off step when `n - 1` waits are already done in this call: 2, 4, 8, 16, 30, 30 ..."""
        return min(self.max_backoff_s, self.base_wait_s * 2.0 ** min(max(n, 1) - 1, 30))
