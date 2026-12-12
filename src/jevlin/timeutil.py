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
    if stamp is None or stamp.match["sep"] != "T" or stamp.match["utc"] != "Z" or not _whole_micros(stamp):
        raise ValueError("not an RFC 3339 UTC time ending in Z")
    return stamp.wall(dt.UTC)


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

# Every timestamp the cutoff check compares is read with the pattern below, never with the standard library's ISO
# parser, whose accepted forms change from one Python version to the next. In order, with ASCII digits only:
# - the date, YYYY-MM-DD;
# - one separator: T, t or a space;
# - the time: hh:mm, then :ss if present, then a fraction if present (a point or a comma, then one or more digits);
# - the zone, if present: Z, z or an offset. An offset is a sign and two hour digits, optionally followed by minutes
#   and then seconds, with colons between all of them or none; its seconds may carry a fraction. No zone means UTC.
# `read_stamp` then range-checks each field (a day that exists, hours up to 23, minutes and seconds up to 59), so
# 24:00 and leap seconds are not read. `parse_z` and `parse_saved_at` accept only a part of it.
_STAMP = re.compile(
    r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})(?P<sep>[Tt ])"
    r"(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2})(?::(?P<second>[0-9]{2})(?:(?P<point>[.,])(?P<fraction>[0-9]+))?)?"
    r"(?:(?P<utc>[Zz])|(?P<sign>[+-])(?P<off_h>[0-9]{2})(?:"
    r":(?P<off_m>[0-9]{2})(?::(?P<off_s>[0-9]{2})(?:[.,](?P<off_f>[0-9]+))?)?"
    r"|(?P<off_bm>[0-9]{2})(?:(?P<off_bs>[0-9]{2})(?:[.,](?P<off_bf>[0-9]+))?)?"
    r")?)?"
)
_ONE_US = dt.timedelta(microseconds=1)
_YEAR_ONE = dt.datetime(1, 1, 1)
US_PER_DAY = 86_400_000_000
# Keeping six digits of a fraction drops less than a microsecond from it. A timestamp has at most two fractions (in
# its time and in its offset), so the moment it names is less than 2 microseconds after the one read from it.
OVER_PRECISE_US = 2


class Stamp(NamedTuple):
    """What `read_stamp` found: each field as written, and the match itself for callers that accept less."""

    match: re.Match[str]
    date: dt.date
    hour: int
    minute: int
    second: int
    micro: int  # the fraction's first six digits, in microseconds
    offset_us: int | None  # how far east of UTC the zone is, in microseconds: 0 for Z, None when no zone is written
    over_precise: bool  # a fraction (of the time or of the offset) has a digit other than 0 after its sixth

    def wall(self, tz: dt.tzinfo | None = None) -> dt.datetime:
        """The date and time as written, with `tz` attached."""
        d = self.date
        return dt.datetime(d.year, d.month, d.day, self.hour, self.minute, self.second, self.micro, tzinfo=tz)

    def instant(self) -> int:
        """The moment as an int: microseconds since the start of 0001-01-01 UTC (below zero for an earlier one). With
        no zone the time is taken as UTC. Plain integers, so a value near either end of the calendar cannot
        overflow."""
        return (self.wall() - _YEAR_ONE) // _ONE_US - (self.offset_us or 0)


def instant_of(t: dt.datetime) -> int:
    """`Stamp.instant` for an aware datetime. A naive one is a ValueError."""
    offset = t.utcoffset()
    if offset is None:
        raise ValueError("a naive datetime has no instant")
    return (t.replace(tzinfo=None) - _YEAR_ONE) // _ONE_US - offset // _ONE_US


def _micros(digits: str) -> int:
    """Up to six fraction digits as microseconds; the rest are dropped."""
    return int(digits[:6].ljust(6, "0"))


def read_stamp(text: str) -> Stamp | None:
    """The whole of `text` read with the timestamp pattern above, or None when it does not match or a field is out of
    range. Never raises."""
    m = _STAMP.fullmatch(text)
    if m is None:
        return None
    hour, minute, second = int(m["hour"]), int(m["minute"]), int(m["second"] or 0)
    off_hours = int(m["off_h"] or 0)
    off_minutes = int(m["off_m"] or m["off_bm"] or 0)
    off_seconds = int(m["off_s"] or m["off_bs"] or 0)
    ceilings = ((hour, 23), (off_hours, 23), (minute, 59), (second, 59), (off_minutes, 59), (off_seconds, 59))
    if any(value > ceiling for value, ceiling in ceilings):
        return None
    try:
        date = dt.date(int(m["year"]), int(m["month"]), int(m["day"]))
    except ValueError:
        return None
    fraction: str = m["fraction"] or ""
    off_fraction: str = m["off_f"] or m["off_bf"] or ""
    offset: int | None = None
    if m["utc"] is not None:
        offset = 0
    elif m["sign"] is not None:
        span = dt.timedelta(hours=off_hours, minutes=off_minutes, seconds=off_seconds) // _ONE_US
        span += _micros(off_fraction)
        offset = span if m["sign"] == "+" else -span
    over_precise = len(fraction.rstrip("0")) > 6 or len(off_fraction.rstrip("0")) > 6
    return Stamp(m, date, hour, minute, second, _micros(fraction), offset, over_precise)


def _whole_micros(stamp: Stamp) -> bool:
    """True when the stamp has seconds, and any fraction is a point and at most six digits."""
    m = stamp.match
    second: str | None = m["second"]
    point: str | None = m["point"]
    fraction: str | None = m["fraction"]
    return second is not None and (fraction is None or (point == "." and len(fraction) <= 6))


def parse_saved_at(value: object) -> dt.datetime | None:
    """A copy's `saved_at` as an aware datetime in the offset it was written in, or None. Only RFC 3339 is read:
    the timestamp pattern with a T or t (not a space), seconds with at most six fraction digits after a point, and Z,
    z or an offset written +hh:mm or -hh:mm. A longer fraction is None rather than shortened, since shortening could
    move a later copy onto the cutoff. A value that cannot be converted to UTC is None too. Never raises."""
    stamp = read_stamp(value) if isinstance(value, str) else None
    if stamp is None or stamp.match["sep"] == " " or not _whole_micros(stamp):
        return None
    m = stamp.match
    if m["utc"] is None and (m["off_m"] is None or m["off_s"] is not None):
        return None  # no zone, or an offset not written as hh:mm
    try:
        saved = stamp.wall(dt.timezone(dt.timedelta(microseconds=stamp.offset_us or 0)))
        saved.astimezone(dt.UTC)
    except (ValueError, OverflowError):
        return None
    return saved


# The date forms the cutoff check reads, each with how its groups name a day:
# - "ymd": year, month, day (YYYY-MM-DD, YYYY/MM/DD, YYYYMMDD);
# - "ywd": ISO year, week, weekday (YYYY-Www-D, YYYYWwwD);
# - "yw": ISO year and week, which stands for the week's last day, its Sunday (YYYY-Www, YYYYWww). Not where the
#   week day follows it (a hyphen and a digit after YYYY-Www, a digit after YYYYWww): ISO 8601 reads that digit as
#   the day, so the value is a week date, never a week followed by other text;
# - "yd": year and day of the year (YYYY-DDD).
_DATE_FORMS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})"), "ymd"),
    (re.compile(r"([0-9]{4})/([0-9]{2})/([0-9]{2})"), "ymd"),
    (re.compile(r"([0-9]{4})([0-9]{2})([0-9]{2})"), "ymd"),
    (re.compile(r"([0-9]{4})-W([0-9]{2})-([0-9])"), "ywd"),
    (re.compile(r"([0-9]{4})W([0-9]{2})([0-9])"), "ywd"),
    (re.compile(r"([0-9]{4})-W([0-9]{2})(?!-[0-9])"), "yw"),
    (re.compile(r"([0-9]{4})W([0-9]{2})(?![0-9])"), "yw"),
    (re.compile(r"([0-9]{4})-([0-9]{3})"), "yd"),
)


def _form_day(m: re.Match[str], kind: str) -> dt.date | None:
    """The day a match of one of `_DATE_FORMS` names, built by hand (`date`, `date.fromisocalendar`, ordinal
    arithmetic), or None when there is no such day."""
    try:
        if kind == "ymd":
            return dt.date(int(m[1]), int(m[2]), int(m[3]))
        if kind == "ywd":
            return dt.date.fromisocalendar(int(m[1]), int(m[2]), int(m[3]))
        if kind == "yw":
            return dt.date.fromisocalendar(int(m[1]), int(m[2]), 7)
        year, ordinal = int(m[1]), int(m[2])
        if year < 1 or not 1 <= ordinal <= (366 if calendar.isleap(year) else 365):
            return None
        return dt.date(year, 1, 1) + dt.timedelta(days=ordinal - 1)
    except (ValueError, OverflowError):
        return None


def date_only(text: str) -> dt.date | None:
    """The day a date-only value names, or None. The whole text must be one of the date forms in ASCII digits:
    `YYYY-MM-DD`, `YYYY/MM/DD`, `YYYYMMDD`, `YYYY-Www-D`, `YYYYWwwD` (ISO week dates), `YYYY-Www`, `YYYYWww` (an ISO
    week, read as its last day) or `YYYY-DDD` (an ordinal day), and name a day that exists. The same on every Python
    version. Never raises."""
    for form, kind in _DATE_FORMS:
        m = form.fullmatch(text)
        if m is not None:
            return _form_day(m, kind)
    return None


def dates_at_start(text: str) -> list[tuple[dt.date, int]]:
    """Every (day, length) where one of the date forms of `date_only`, read by itself, starts `text` and names a day.
    Where two forms both match, each gives its own entry; a week alone is not read where its week day follows. Never
    raises."""
    found: list[tuple[dt.date, int]] = []
    for form, kind in _DATE_FORMS:
        m = form.match(text)
        if m is not None:
            day = _form_day(m, kind)
            if day is not None:
                found.append((day, m.end()))
    return found
