# jevlin

A Python client for the Jevlin API: search, page reads, and dated search with a cutoff guard. It is synchronous and uses the Python standard library only (Python 3.11 or later). No `curl` or any other binary is needed.

## Quickstart

```
pip install jevlin
```

```python
from jevlin import Client
print(Client().search("example query").candidates)
```

Set `JEVLIN_API_KEY` to a key from https://platform.jevlin.ai. Documentation is at https://docs.jevlin.ai and the API reference at https://docs.jevlin.ai/api.

On macOS, the python.org installers ship Python without trust roots, and the client uses the system's trust roots as Python sees them. Run the "Install Certificates" step once (`Install Certificates.command` in that Python's folder under Applications), or set `SSL_CERT_FILE` to a CA bundle. Without either, every call fails certificate verification (`CERTIFICATE_VERIFY_FAILED`, raised as a `TransportError`).

## A dated search

```python
import datetime as dt
from jevlin import Client

client = Client()
result = client.search(
    "example query",
    as_of=dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc),
    undated="drop",
)
for candidate in result.candidates:
    for citation in candidate.citations:
        print(citation.url, citation.published, citation.date_evidence)
```

Every call with an `as_of` is checked by a `DatedGuard`: the request is refused before it is sent unless it is at the cutoff and holds only fields this package builds, and a response is refused (`SnapshotGuardError`) if it was served at another cutoff or holds a result published after the cutoff's UTC day. A `published` in RFC 3339 with a zone, or a bare date, is compared by its UTC day; any other text is refused when its first ten characters are a calendar date after that day (so `2026-03-05T10:00:00`, with no zone, is refused under a 1 March cutoff), and accepted otherwise. Pass your own `DatedGuard(as_of, allowed_providers=..., read_providers=...)` as `guard=` to also limit which providers may answer. `as_of` is an aware `datetime` or an RFC 3339 string with `Z` or an offset, in whole seconds; a naive datetime or a fractional second is a `ValueError`.

`client.fetch(["https://example.com/a"], as_of=...)` reads one to five pages, each named by a URL or by a `source_id` from a merged view. A dated read is refused like a search: served at another cutoff, or with a page whose `published` is after the cutoff's UTC day (by the same rules).

To train or evaluate an agent on dated questions, see [`environments/jevlin_dated_search`](environments/jevlin_dated_search/README.md): 46 questions, each answered with search and reads limited to its own date. It is a separate project and is not part of the `jevlin` package.

## Keys

The supported ways to get a key are `KeySource.from_file`, `KeySource.from_env` and the default of `Client()` (the `JEVLIN_API_KEY` variable). `Client` takes a `Secret`, never a plain `str`: a string key is a `ValueError`. `Client()` with no key reads `JEVLIN_API_KEY` once, when it is built, and its base URL defaults to `https://api.jevlin.ai` (`jevlin.DEFAULT_BASE_URL`); a missing or unusable variable is a `ConfigError`. Another https host needs `allow_custom_base_url=True`.

- `KeySource.from_file(path)`: the file must be a regular file (a symlink is refused), hold the key alone on one line, be at most 4096 bytes, and be mode 0600 (no group or other bits). It is read as UTF-8, and one leading byte-order mark (as Windows editors write) is dropped. The mode check is skipped on Windows, where mode bits mean nothing: keep the file in a directory only you can read.
- `KeySource.from_env("JEVLIN_API_KEY")`: the name must be a variable name (letters, digits, underscores), and the variable must be set and hold the key alone.

Surrounding whitespace is stripped. What is left must be printable ASCII with no spaces, 1 to 4096 characters: a key with a byte-order mark inside it, a typographic quote or an accented letter is a `ConfigError`. No `ConfigError` names the value, the path or the variable, so a key passed where a path or a name belongs is not shown either.

The key is held only in memory. A response string that holds the active key (16 characters or more) is returned with it replaced by `<redacted>`. `repr`, `str` and `format` of a `Secret` and of a `Client` show `<redacted>`, a `Secret` cannot be pickled or copied, and no error message, log record or debug output holds the key. The transport builds its handlers at debug level 0, so a process-wide `http.client.HTTPConnection.debuglevel = 1` set for some other library never prints a request.

## Waits and retries

`RetryPolicy` defaults: the client waits up to 300 s for one `Retry-After` and 600 s in total per call; a longer `Retry-After` raises `RetryAfterTooLong`, and a call that would pass the total raises `RateLimitExhausted`. Both are `RateLimited`. A valid `Retry-After` is whole seconds and is never cut short, but it is a floor, not the exact wait: a 429 waits the larger of it and the back-off step, and a 5xx the larger of it and `base_wait_s` (so `Retry-After: 1` on a first 429 waits 2 s). Anything else (`nan`, a sign, a decimal, an HTTP date) is ignored and the client backs off 2, 4, 8, 16, then 30 s. One retry follows a 5xx; a second 5xx raises `ServerError`. Each `RetryPolicy` field is at most 86,400 s (one day), so no wait can pass the platform's sleep limit.

A call that gets no HTTP response (a timeout, a failed connection) is never retried: the request may have been served and charged. It raises `TransportError`.

Each attempt is cut at `timeout_s` (90 s by default), from opening the connection to the last byte of the response: a server, proxy or TLS handshake that trickles bytes cannot hold a call past it, and the attempt raises `TransportError`. A body that arrived in full by its `Content-Length` or its last chunk is returned even if the deadline passes just after; one that ends only when the server closes the connection is a `TransportError` then, since a cut looks the same. `timeout_s` is also the socket timeout of each read and write; it is above 0 and at most 3600 s. A name lookup or TCP connect still in progress when the deadline passes is not interrupted; the attempt ends as soon as it returns (the connect waits at most `timeout_s` for each address). On Windows a cut read ends when the next byte arrives; if the server goes silent instead, the socket timeout ends it, so one attempt can take up to about twice `timeout_s` there.

The transport speaks HTTPS only, verifies certificates, follows no redirect (a 3xx is an `UnexpectedResponse`), and reads at most 8 MiB of response (a larger one is an `UnexpectedResponse`). Anything else that goes wrong inside the transport is a `TransportError`: no exception from `urllib` or `http.client`, whose text could hold a header, reaches the caller.

The default transport honours `HTTPS_PROXY` and `NO_PROXY` (and, on macOS, the system proxy settings). Through a proxy the key travels only inside the TLS tunnel: the proxy sees `CONNECT api.jevlin.ai:443`, never the `Authorization` header, and the certificate is still checked against the Jevlin host (a TLS-intercepting proxy needs a certificate authority the system trusts). With `allow_loopback=True`, for a local stub, no proxy is used.

`UrllibTransport(opener=...)` accepts any opener, as a test seam. An injected opener carries its own TLS settings and its own deadline: the checks above and the per-attempt timer cover only the transport's built-in opener.
