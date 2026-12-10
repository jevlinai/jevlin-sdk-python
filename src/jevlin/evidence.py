"""Typed date evidence: what the service says about a result's date relative to the cutoff."""
import enum

from .errors import UnexpectedResponse


class DateEvidence(enum.StrEnum):
    """What the service says about a result's date relative to the cutoff's UTC day."""

    PUBLISHED_BEFORE = "published_before"
    SAME_DAY = "same_day"
    UNDATED = "undated"


def lookup_date_evidence(value: object) -> DateEvidence | None:
    """The member for a known value, else None. Never raises."""
    if isinstance(value, str):
        try:
            return DateEvidence(value)
        except ValueError:
            return None
    return None


def parse_date_evidence(value: object, *, request_id: str | None = None) -> DateEvidence | None:
    """Absent or null is None (never inferred from `published`). An unknown value is an UnexpectedResponse
    that names the field and nothing the server sent."""
    if value is None:
        return None
    found = lookup_date_evidence(value)
    if found is None:
        raise UnexpectedResponse("unknown date_evidence value", status=200, request_id=request_id)
    return found
