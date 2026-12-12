"""Times: held as aware UTC datetimes, sent as RFC 3339 UTC with a Z and whole seconds."""
import calendar
import datetime as dt
import re
from typing import NamedTuple

# a date, or a date and a time with a zone. ASCII digits only, the whole string.
_PUBLISHED = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})"
    r"(?:[Tt ]([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,9}))?([Zz]|[+-][0-9]{2}:[0-9]{2}))?"
)


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def parse_z(s: object) -> dt.datetime:
    """Parse a stored time: the whole string must be `YYYY-MM-DDTHH:MM:SS`, with at most six fraction digits after a
    point, and a literal Z, in ASCII digits. It is read by the timestamp grammar (see `read_stamp`), so 24:00, a leap
    second and any other form are a ValueError on every Python version."""
    stamp = read_stamp(s) if isinstance(s, str) else None
    if stamp is None or stamp.match["sep"] != "T" or stamp.match["utc"] != "Z" or not _to_the_microsecond(stamp):
        raise ValueError("not an RFC 3339 UTC time ending in Z")
    return stamp.written(dt.UTC)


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


# ---------------------------------------------------------------------------------------------- the cutoff check

# The one grammar for a timestamp the cutoff check compares. Every field is read from its own group and built by hand,
# never by `fromisoformat`, so a value reads the same on every Python version. ASCII digits only, matched against the
# whole text: YYYY-MM-DD; then T, t or a space; then hh:mm, optionally followed by :ss and a fraction (a point or a
# comma, then any number of digits); then Z, z, an offset, or no zone. An offset is + or - and hh, hhmm, hh:mm, hhmmss
# or hh:mm:ss, with a fraction after its seconds. The date must exist, hours run 00-23 and minutes and seconds 00-59,
# so 24:00 and a leap second are not read. Each caller narrows it further (`parse_z`, `parse_saved_at`).
_STAMP = re.compile(
    r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})(?P<sep>[Tt ])"
    r"(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2})(?::(?P<second>[0-9]{2})(?:(?P<point>[.,])(?P<fraction>[0-9]+))?)?"
    r"(?:(?P<utc>[Zz])|(?P<sign>[+-])(?P<off_h>[0-9]{2})(?:"
    r":(?P<off_m>[0-9]{2})(?::(?P<off_s>[0-9]{2})(?:[.,](?P<off_f>[0-9]+))?)?"
    r"|(?P<off_bm>[0-9]{2})(?:(?P<off_bs>[0-9]{2})(?:[.,](?P<off_bf>[0-9]+))?)?"
    r")?)?"
)
_US = 1_000_000
DAY_US = 86_400 * _US
# A fraction with more than six digits that are not trailing zeros is read to its first six. Each such cut moves the
# value read by less than a microsecond, so the instant written is less than 2 microseconds after the one read.
OVER_PRECISE_US = 2


class Stamp(NamedTuple):
    """A timestamp the grammar read (`read_stamp`): its fields as written, and the match for narrower checks."""

    match: re.Match[str]
    date: dt.date
    hour: int
    minute: int
    second: int
    micro: int  # the first six fraction digits, as microseconds
    offset_us: int | None  # east of UTC in microseconds (Z is 0); None when no zone is written
    over_precise: bool  # a fraction, in the time or in the offset, with more than six digits once trailing zeros go

    def utc_us(self) -> int:
        """The instant in microseconds from 0001-01-01T00:00:00Z, negative before it; no zone reads as UTC. Integers
        only, so no value overflows."""
        local = (self.date.toordinal() - 1) * 86_400 + self.hour * 3600 + self.minute * 60 + self.second
        return local * _US + self.micro - (self.offset_us or 0)

    def written(self, tz: dt.tzinfo) -> dt.datetime:
        """The date and time as written, with `tz`."""
        d = self.date
        return dt.datetime(d.year, d.month, d.day, self.hour, self.minute, self.second, self.micro, tzinfo=tz)


def _six(fraction: str | None) -> int:
    """A fraction's first six digits as microseconds (0 when there is none)."""
    return int((fraction or "")[:6].ljust(6, "0"))


def read_stamp(text: str) -> Stamp | None:
    """`text` read by the timestamp grammar (the whole text), or None. Never raises."""
    m = _STAMP.fullmatch(text)
    if m is None:
        return None
    hour, minute, second = int(m["hour"]), int(m["minute"]), int(m["second"] or 0)
    off_h, off_m, off_s = int(m["off_h"] or 0), int(m["off_m"] or m["off_bm"] or 0), int(m["off_s"] or m["off_bs"] or 0)
    if hour > 23 or off_h > 23 or max(minute, second, off_m, off_s) > 59:
        return None
    try:
        date = dt.date(int(m["year"]), int(m["month"]), int(m["day"]))
    except ValueError:
        return None
    fraction: str | None = m["fraction"]
    off_fraction: str | None = m["off_f"] or m["off_bf"]
    offset: int | None = None
    if m["sign"] is not None:
        offset = (off_h * 3600 + off_m * 60 + off_s) * _US + _six(off_fraction)
        if m["sign"] == "-":
            offset = -offset
    elif m["utc"] is not None:
        offset = 0
    over = any(f is not None and len(f.rstrip("0")) > 6 for f in (fraction, off_fraction))
    return Stamp(m, date, hour, minute, second, _six(fraction), offset, over)


def _to_the_microsecond(stamp: Stamp) -> bool:
    """True when the stamp has seconds and, if it has a fraction, at most six digits after a point."""
    m = stamp.match
    second: str | None = m["second"]
    point: str | None = m["point"]
    fraction: str | None = m["fraction"]
    return second is not None and (fraction is None or (point == "." and len(fraction) <= 6))


def parse_saved_at(value: object) -> dt.datetime | None:
    """A copy's `saved_at` as an aware datetime in the offset it was written in, or None. The timestamp grammar,
    narrowed to RFC 3339: T or t (not a space), seconds with at most six fraction digits after a point, and Z, z or an
    offset written as +hh:mm or -hh:mm. More digits are None, never cut: a cut could move a later value onto the
    cutoff. An instant that cannot be converted to UTC is None too. Never raises."""
    stamp = read_stamp(value) if isinstance(value, str) else None
    if stamp is None or stamp.match["sep"] == " " or not _to_the_microsecond(stamp):
        return None
    m = stamp.match
    if m["utc"] is None and (m["off_m"] is None or m["off_s"] is not None):
        return None  # no zone, or an offset not written as hh:mm
    try:
        saved = stamp.written(dt.timezone(dt.timedelta(microseconds=stamp.offset_us or 0)))
        saved.astimezone(dt.UTC)
    except (ValueError, OverflowError):
        return None
    return saved


def utc_us(t: dt.datetime) -> int:
    """An aware datetime as microseconds from 0001-01-01T00:00:00Z (see `Stamp.utc_us`). A naive one is a
    ValueError."""
    offset = t.utcoffset()
    if offset is None:
        raise ValueError("a naive datetime has no instant")
    local = (t.toordinal() - 1) * 86_400 + t.hour * 3600 + t.minute * 60 + t.second
    return local * _US + t.microsecond - offset // dt.timedelta(microseconds=1)


# date-only forms, each matched against the whole text: three with (year, month, day) groups, an ISO week day and an
# ordinal day
_CALENDAR_DAYS = (
    re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})"),
    re.compile(r"([0-9]{4})/([0-9]{2})/([0-9]{2})"),
    re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})"),
)
_WEEK_DAY = re.compile(r"([0-9]{4})-W([0-9]{2})-([0-9])")
_ORDINAL_DAY = re.compile(r"([0-9]{4})-([0-9]{3})")


def date_only(text: str) -> dt.date | None:
    """The day a date-only value names, or None. The whole text must be `YYYY-MM-DD`, `YYYY/MM/DD`, `YYYYMMDD`,
    `YYYY-Www-D` (an ISO week day) or `YYYY-DDD` (an ordinal day) in ASCII digits, and name a day that exists. Built
    by hand (`date`, `date.fromisocalendar`, ordinal arithmetic), the same on every Python version. Never raises."""
    try:
        for form in _CALENDAR_DAYS:
            m = form.fullmatch(text)
            if m is not None:
                return dt.date(int(m[1]), int(m[2]), int(m[3]))
        m = _WEEK_DAY.fullmatch(text)
        if m is not None:
            return dt.date.fromisocalendar(int(m[1]), int(m[2]), int(m[3]))
        m = _ORDINAL_DAY.fullmatch(text)
        if m is not None:
            year, ordinal = int(m[1]), int(m[2])
            if year < 1 or not 1 <= ordinal <= (366 if calendar.isleap(year) else 365):
                return None
            return dt.date(year, 1, 1) + dt.timedelta(days=ordinal - 1)
    except (ValueError, OverflowError):
        return None
    return None
