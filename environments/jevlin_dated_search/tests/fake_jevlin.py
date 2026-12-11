"""A fake Jevlin API for the tests: a transport that answers from a function and records every call.

Placeholders only: pages on example.com and example.org, invented titles and text, and the one test key. No real
search result or page text."""
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from jevlin import Client, HttpResponse, Secret

SENTINEL = "sr-SENTINELKEY-0f3a9c51d2"  # the one test key
PAGE_A = "https://example.com/a"
PAGE_B = "https://example.org/b"


def https(host: str, path: str = "/") -> str:
    """An https URL on `host`, joined here so the test files name hosts, not links."""
    return "https://" + host + path


@dataclass
class Call:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes | None

    def json(self) -> dict[str, Any]:
        assert self.body is not None
        value: dict[str, Any] = json.loads(self.body)
        return value


def ok(body: Mapping[str, object]) -> HttpResponse:
    return HttpResponse(status=200, body=json.dumps(body).encode(), seconds=0.01, headers={})


def entry(url: str = PAGE_A, published: str | None = None, title: str = "Example title") -> dict[str, object]:
    """One merged search result."""
    m: dict[str, object] = {
        "url": url,
        "canonical_url": url,
        "source_id": "s_" + "0" * 32,
        "title": title,
        "excerpts": ["Example snippet."],
    }
    if published is not None:
        m["published"] = published
    return m


def search_reply(cutoff: str, *entries: dict[str, object]) -> HttpResponse:
    """A 200 to a merged search dated at `cutoff`."""
    return ok(
        {
            "request_id": "req-0001",
            "query": "example query",
            "chosen": -1,
            "candidates": [
                {"provider": "perplexity-search", "kind": "retrieval", "tier": "core", "status": "ok", "citations": []}
            ],
            "decision": {"providers": ["perplexity-search"]},
            "usage": {"cost_micros": 5000, "latency_ms": 120, "cache_hit": False},
            "as_of": cutoff,
            "filters_applied": {
                "as_of": {"cutoff": cutoff, "dropped": 0, "published_before": len(entries), "same_day": 0, "undated": 0}
            },
            "merged": list(entries),
        }
    )


def page(url: str = PAGE_A, content: str = "Example text.", published: str | None = None) -> dict[str, object]:
    p: dict[str, object] = {"url": url, "status": "ok", "provider": "perplexity", "title": "Example title", "content": content}
    if published is not None:
        p["published"] = published
    return p


def fetch_reply(cutoff: str, *pages: dict[str, object]) -> HttpResponse:
    """A 200 to a page read dated at `cutoff`."""
    return ok(
        {
            "request_id": "req-fetch-0001",
            "pages": list(pages),
            "usage": {"cost_micros": 2000, "latency_ms": 200},
            "as_of": cutoff,
        }
    )


class FakeJevlin:
    """A transport: `respond(call)` answers each call, and every call is kept in `calls`. Never opens a socket."""

    def __init__(self, respond: Callable[[Call], HttpResponse]) -> None:
        self.respond = respond
        self.calls: list[Call] = []

    def request(
        self, method: str, url: str, *, headers: Mapping[str, str], body: bytes | None, timeout_s: float
    ) -> HttpResponse:
        call = Call(method, url, dict(headers), body)
        self.calls.append(call)
        return self.respond(call)


def echo_cutoff(*entries: dict[str, object], pages: tuple[dict[str, object], ...] = ()) -> Callable[[Call], HttpResponse]:
    """A responder that answers each call at the cutoff the call sent: searches with `entries`, reads with `pages`
    (the first page by default)."""

    def respond(call: Call) -> HttpResponse:
        body = call.json()
        cutoff = body["as_of"]
        if call.url.endswith("/search"):
            return search_reply(cutoff, *entries)
        return fetch_reply(cutoff, *(pages or (page(body["pages"][0]["url"]),)))

    return respond


def fake_client(respond: Callable[[Call], HttpResponse]) -> tuple[Client, FakeJevlin]:
    transport = FakeJevlin(respond)
    return Client(key=Secret(SENTINEL), transport=transport, sleep=lambda _s: None), transport
