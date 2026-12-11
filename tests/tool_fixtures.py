"""Fixtures for the tool layer's tests. Placeholders only: example.com and example.org pages, and the answer-key
hosts of the default rules as bare host names. A URL on one of those hosts is joined at runtime (`url`), so the
content rule's allowed hosts stay example.com and example.org."""
import threading
from collections.abc import Callable, Mapping
from typing import Any

from jevlin import AsyncClient, Client, HttpResponse, Secret
from tests.fakes import BASE_URL, SENTINEL, Call, FakeSleep, candidate, fetch_body, merged_entry, ok, search_body

NOON = "2026-03-01T12:00:00Z"
MIDNIGHT = "2026-03-01T00:00:00Z"


def url(host: str, path: str = "/") -> str:
    """An https URL on `host`."""
    return "https://" + host + path


def entry(
    page_url: str = "https://example.com/a",
    published: str | None = None,
    canonical: str | None = None,
    title: str = "Example title 1",
) -> dict[str, object]:
    """A merged entry: `canonical_url` is the URL unless given."""
    m = merged_entry(page_url, published)
    m["title"] = title
    if canonical is not None:
        m["canonical_url"] = canonical
    return m


def search_reply(cutoff: str | None, *entries: dict[str, object], source: str | None = None) -> HttpResponse:
    """A 200 to a merged search at `cutoff` (None: a live search, no as_of echoed)."""
    return ok(search_body(as_of=cutoff, candidates=[candidate([])], merged=list(entries), source=source))


def page(
    status: str = "ok",
    content: str | None = "Example text.",
    title: str | None = "Example title 1",
    reason: str | None = None,
    page_url: str = "https://example.com/a",
) -> dict[str, object]:
    p: dict[str, object] = {"url": page_url, "status": status, "provider": "perplexity"}
    if content is not None:
        p["content"] = content
    if title is not None:
        p["title"] = title
    if reason is not None:
        p["reason"] = reason
    return p


def fetch_reply(cutoff: str | None, *pages: dict[str, object]) -> HttpResponse:
    return ok(fetch_body(as_of=cutoff, pages=list(pages)))


def sync_client(transport: Any, **kwargs: Any) -> Client:
    return Client(BASE_URL, Secret(SENTINEL), transport=transport, sleep=FakeSleep(), **kwargs)


def async_client(transport: Any, max_concurrency: int = 8, **kwargs: Any) -> AsyncClient:
    return AsyncClient(
        BASE_URL, Secret(SENTINEL), transport=transport, sleep=FakeSleep(), max_concurrency=max_concurrency, **kwargs
    )


class BlockingTransport:
    """Thread-safe: records each call and the most calls in flight at once (`peak`), and holds every call until
    `release` is set. `respond(call)` gives the answer."""

    def __init__(self, respond: Callable[[Call], HttpResponse]) -> None:
        self._respond = respond
        self.release = threading.Event()
        self._cond = threading.Condition()
        self.calls: list[Call] = []
        self.in_flight = 0
        self.peak = 0
        self.finished = 0

    def request(
        self, method: str, url: str, *, headers: Mapping[str, str], body: bytes | None, timeout_s: float
    ) -> HttpResponse:
        call = Call(method, url, dict(headers), body, timeout_s)
        with self._cond:
            self.calls.append(call)
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
            self._cond.notify_all()
        try:
            if not self.release.wait(10):
                raise AssertionError("BlockingTransport was never released")
            return self._respond(call)
        finally:
            with self._cond:
                self.in_flight -= 1
                self.finished += 1
                self._cond.notify_all()

    def wait_for(self, predicate: Callable[[], bool], timeout_s: float = 10.0) -> bool:
        """Block (a thread, not the event loop: call it through `asyncio.to_thread`) until `predicate()` holds."""
        with self._cond:
            return self._cond.wait_for(predicate, timeout_s)
