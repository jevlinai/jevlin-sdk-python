"""jevlin: a standard-library-only Python client for the Jevlin API. Search, page reads and dated search."""
import logging as _logging

from ._version import __version__
from .client import DEFAULT_BASE_URL, Client, Gate, Limiter, Reply
from .errors import (
    AuthError,
    ConfigError,
    JevlinError,
    RateLimitExhausted,
    RateLimited,
    RequestRefused,
    RetryAfterTooLong,
    ServerError,
    SnapshotGuardError,
    TransportError,
    UnexpectedResponse,
)
from .evidence import DateEvidence
from .guard import DatedGuard
from .keys import KeySource, Secret
from .retry import RetryPolicy, parse_retry_after
from .transport import HttpResponse, Transport, UrllibTransport
from .types import (
    AsOfCounts,
    CallRecord,
    Candidate,
    Citation,
    FetchedPage,
    FetchResult,
    MergedPage,
    SearchResult,
    Usage,
)

_logging.getLogger("jevlin").addHandler(_logging.NullHandler())

__all__ = [
    "AsOfCounts",
    "AuthError",
    "CallRecord",
    "Candidate",
    "Citation",
    "Client",
    "ConfigError",
    "DEFAULT_BASE_URL",
    "DateEvidence",
    "DatedGuard",
    "FetchResult",
    "FetchedPage",
    "Gate",
    "HttpResponse",
    "JevlinError",
    "KeySource",
    "Limiter",
    "MergedPage",
    "RateLimitExhausted",
    "RateLimited",
    "Reply",
    "RequestRefused",
    "RetryAfterTooLong",
    "RetryPolicy",
    "SearchResult",
    "Secret",
    "ServerError",
    "SnapshotGuardError",
    "Transport",
    "TransportError",
    "UnexpectedResponse",
    "UrllibTransport",
    "Usage",
    "__version__",
    "parse_retry_after",
]
