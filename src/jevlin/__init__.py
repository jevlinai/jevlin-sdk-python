"""jevlin: a standard-library-only Python client for the Jevlin API. Search, page reads and dated search."""
import logging as _logging

from ._version import __version__
from .account import Account, FastSet, FastSets, Limits, LimitsState
from .aio import AsyncClient
from .client import DEFAULT_BASE_URL, Client, Gate, Limiter, Reply
from .errors import (
    AuthError,
    ConfigError,
    JevlinError,
    RateLimitExhausted,
    RateLimited,
    RequestRefused,
    RetryAfterTooLong,
    RunKeyNotRevoked,
    RunKeyMismatch,
    RunKeyWriteError,
    ServerError,
    SnapshotGuardError,
    TransportError,
    UnexpectedResponse,
)
from .evidence import DateEvidence
from .guard import DatedGuard
from .keys import KeySource, Secret
from .retry import RetryPolicy, parse_retry_after
from .rollouts import (
    ManagedRollout,
    OutcomesDeleted,
    OutcomeStored,
    RolloutExportPage,
    Rollouts,
    RolloutSummary,
    SearchProvider,
)
from .run_keys import KeyBudget, MintResult, RunKeyInfo
from .traces import FeedbackEvent, FeedbackType, Trace, TracePage, Traces, TraceSummary
from .transport import HttpResponse, Transport, UrllibTransport
from .types import (
    AsOfCounts,
    CallRecord,
    Candidate,
    Citation,
    FetchedPage,
    FetchResult,
    FoundBy,
    MergedPage,
    SearchResult,
    Usage,
)

_logging.getLogger("jevlin").addHandler(_logging.NullHandler())

__all__ = [
    "Account",
    "AsOfCounts",
    "AsyncClient",
    "AuthError",
    "CallRecord",
    "Candidate",
    "Citation",
    "Client",
    "ConfigError",
    "DEFAULT_BASE_URL",
    "DateEvidence",
    "DatedGuard",
    "FastSet",
    "FastSets",
    "FeedbackEvent",
    "FeedbackType",
    "FetchResult",
    "FetchedPage",
    "FoundBy",
    "Gate",
    "HttpResponse",
    "JevlinError",
    "KeyBudget",
    "KeySource",
    "Limiter",
    "Limits",
    "LimitsState",
    "ManagedRollout",
    "MergedPage",
    "MintResult",
    "OutcomeStored",
    "OutcomesDeleted",
    "RateLimitExhausted",
    "RateLimited",
    "Reply",
    "RequestRefused",
    "RetryAfterTooLong",
    "RetryPolicy",
    "RolloutExportPage",
    "RolloutSummary",
    "Rollouts",
    "RunKeyInfo",
    "RunKeyNotRevoked",
    "RunKeyMismatch",
    "RunKeyWriteError",
    "SearchProvider",
    "SearchResult",
    "Secret",
    "ServerError",
    "SnapshotGuardError",
    "Trace",
    "TracePage",
    "TraceSummary",
    "Traces",
    "Transport",
    "TransportError",
    "UnexpectedResponse",
    "UrllibTransport",
    "Usage",
    "__version__",
    "parse_retry_after",
]
