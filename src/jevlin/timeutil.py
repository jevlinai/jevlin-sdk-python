"""Times: held as aware UTC datetimes, sent as RFC 3339 UTC with a Z and whole seconds."""
import datetime as dt
import re

_Z = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z")
# a date, or a date and a time with a zone. ASCII digits only, the whole string.
_PUBLISHED = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})"
    r"(?:[Tt ]([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,9}))?([Zz]|[+-][0-9]{2}:[0-9]{2}))?"
)


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def parse_z(s: object) -> dt.datetime:
    """Parse a stored time. It must be RFC 3339 in UTC with a literal Z."""
    if not isinstance(s, str) or not _Z.fullmatch(s):
        raise ValueError("not an RFC 3339 UTC time ending in Z")
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def fmt_z(t: dt.datetime) -> str:
    """UTC, a Z, whole seconds (the service cuts to the second)."""
    u = t.astimezone(dt.UTC)
    return f"{u.year:04d}-{u.month:02d}-{u.day:02d}T{u.hour:02d}:{u.minute:02d}:{u.second:02d}Z"


def utc_day(t: dt.datetime) -> dt.date:
    return t.astimezone(dt.UTC).date()


def _parse(value: object, *, require_time: bool) -> tuple[dt.datetime, str] | None:
    """(aware UTC datetime, the fraction digits as written) or None. Never raises."""
    parsed = _parse_local(value, require_time=require_time)
    if parsed is None:
        return None
    try:
        return parsed[0].astimezone(dt.UTC), parsed[1]
    except (ValueError, OverflowError):
        return None


def _parse_local(value: object, *, require_time: bool) -> tuple[dt.datetime, str] | None:
    """(aware datetime in the offset as written, the fraction digits as written) or None. Never raises."""
    if not isinstance(value, str):
        return None
    m = _PUBLISHED.fullmatch(value)
    if m is None:
        return None
    year, month, day, hh, mi, ss, frac, zone = m.groups()
    try:
        if hh is None:
            if require_time:
                return None
            return dt.datetime(int(year), int(month), int(day), tzinfo=dt.UTC), ""
        if mi is None or ss is None or zone is None:
            return None
        if zone in ("Z", "z"):
            tz = dt.UTC
        else:
            oh, om = int(zone[1:3]), int(zone[4:6])
            if oh > 23 or om > 59:
                return None
            delta = dt.timedelta(hours=oh, minutes=om)
            tz = dt.timezone(-delta if zone[0] == "-" else delta)
        digits = frac or ""
        micro = int(digits.ljust(6, "0")[:6])
        local = dt.datetime(int(year), int(month), int(day), int(hh), int(mi), int(ss), micro, tzinfo=tz)
        local.astimezone(dt.UTC)  # an instant that cannot be converted is unreadable
        return local, digits
    except (ValueError, OverflowError):
        return None


def parse_published(value: object) -> dt.datetime | None:
    """A provider's `published` text as an aware UTC datetime, or None.

    Accepts a bare date (that UTC day) or RFC 3339 with a zone. Anything else, including a year-0001 date with
    a `+` offset or a year-9999 date with a `-` offset that cannot be converted, is None. It never raises.
    """
    parsed = _parse(value, require_time=False)
    return None if parsed is None else parsed[0]


def parse_instant(value: object) -> dt.datetime | None:
    """A response's time (an echoed `as_of`) as an aware UTC datetime: RFC 3339 with a zone, else None."""
    parsed = _parse(value, require_time=True)
    return None if parsed is None else parsed[0]


def parse_instant_local(value: object) -> dt.datetime | None:
    """Like parse_instant, but the datetime keeps the offset it was written in (its own calendar day and hour)."""
    parsed = _parse_local(value, require_time=True)
    return None if parsed is None else parsed[0]


def parse_echo(value: object) -> dt.datetime | None:
    """A cutoff the service echoes (a response's `as_of`, the search filter's cutoff): RFC 3339 with a zone in
    whole seconds, else None. A non-zero fraction is None even when it would truncate to the cutoff (a
    publication date keeps its truncation: see parse_published)."""
    parsed = _parse(value, require_time=True)
    if parsed is None or parsed[1].strip("0") != "":
        return None
    return parsed[0]


def parse_cutoff(value: object, name: str = "as_of") -> dt.datetime:
    """The caller's cutoff as UTC: an aware datetime or an RFC 3339 string with Z or an offset.

    A naive datetime, a string without a zone and a non-zero sub-second part are a ValueError (never taken as
    local time, never rounded).
    """
    if isinstance(value, dt.datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{name} must be timezone-aware")
        if value.microsecond != 0:
            raise ValueError(f"{name} must be in whole seconds")
        try:
            return value.astimezone(dt.UTC)
        except (ValueError, OverflowError):
            raise ValueError(f"{name} is out of range") from None
    if isinstance(value, str):
        parsed = _parse(value, require_time=True)
        if parsed is None:
            raise ValueError(f"{name} must be RFC 3339 with a zone (Z or an offset)")
        if parsed[1].strip("0") != "":
            raise ValueError(f"{name} must be in whole seconds")
        return parsed[0]
    raise ValueError(f"{name} must be an aware datetime or an RFC 3339 string")
