# Errors, retries and limits

## The exceptions

What a call raises for the service, the network or the cutoff guard is a `JevlinError`; an argument the client refuses before sending anything is a `ValueError`. A `JevlinError` has `status` (the HTTP status), `code` (the service's machine code) and `request_id`, each `None` when the service did not give one. Its text is built from the class name and those fields and the numbers a class carries: never from the server's message, a body, a header, a URL's query or a key.

| exception | when |
|---|---|
| `ConfigError` | A key file, an environment variable or an argument is not usable. It is also a `ValueError`. |
| `AuthError` | A refused key (`401`), money (`402`: credit, a spend cap, or a run key's budget), or a key that may not make this call (`403`). |
| `RequestRefused` | Any other `4xx` but `429`: the request was refused as sent. |
| `RateLimited` | A `429` the client did not wait out, with `retry_after_s`. A search or read raises one of its two kinds, `RetryAfterTooLong` (with `ceiling_s`) or `RateLimitExhausted` (with `waited_s`); see [Waits and retries](#waits-and-retries). |
| `ServerError` | A `5xx`, after the one retry a search or read gets. |
| `TransportError` | No HTTP response arrived. Its `reason` is `"timeout"`, `"connection failed"`, `"tls failed"`, `"request failed"` or `None`. |
| `SnapshotGuardError` | The cutoff guard refused a request or a response ([Dated search](dated-search.md)). Never use such an answer: it may hold a page from after the cutoff. |
| `UnexpectedResponse` | A response the client does not understand: its shape, its status, a redirect or its size. |
| `RunKeyWriteError`, `RunKeyMismatch`, `RunKeyNotRevoked` | A run-key mint that went wrong ([Run keys](run-keys.md)). `RunKeyNotRevoked` is a `ServerError`. |
| `CallCapReached`, `SpendCapReached` | In `jevlin.rl`: a `RunBudget` cap; nothing was sent ([Run keys](run-keys.md#limits-for-a-run-jevlinrl)). |

Branch on the class and on `code`, never on the text:

```python
from jevlin import AuthError, Client, RateLimited, RequestRefused

client = Client()
try:
    result = client.search("example query")
except RateLimited as exc:
    print("rate limited; the service asked for", exc.retry_after_s, "seconds")
except (AuthError, RequestRefused) as exc:
    print("refused:", exc.status, exc.code, exc.request_id)
```

[Errors](https://docs.jevlin.ai/api/errors) in the API reference lists every `code` the service sends, and which ones are worth sending again.

## Waits and retries

`RetryPolicy` defaults: the client waits up to 300 s for one `Retry-After` and 600 s in total per call; a longer `Retry-After` raises `RetryAfterTooLong`, and a call that would pass the total raises `RateLimitExhausted`. Both are `RateLimited`. A valid `Retry-After` is whole seconds and is never cut short, but it is a floor, not the exact wait: a 429 waits the larger of it and the back-off step, and a 5xx the larger of it and `base_wait_s` (so `Retry-After: 1` on a first 429 waits 2 s). Anything else (`nan`, a sign, a decimal, an HTTP date) is ignored and the client backs off 2, 4, 8, 16, then 30 s. One retry follows a 5xx; a second 5xx raises `ServerError`. `client.feedback` is the exception: it retries a 429 only ([Feedback](account.md#feedback)). Each `RetryPolicy` field is at most 86,400 s (one day), so no wait can pass the platform's sleep limit.

A call that gets no HTTP response (a timeout, a failed connection) is never retried: the request may have been served and charged. It raises `TransportError`.

## Timeouts and the transport

Each attempt is cut at `timeout_s` (90 s by default), from opening the connection to the last byte of the response: a server, proxy or TLS handshake that trickles bytes cannot hold a call past it, and the attempt raises `TransportError`. A body that arrived in full by its `Content-Length` or its last chunk is returned even if the deadline passes just after; one that ends only when the server closes the connection is a `TransportError` then, since a cut looks the same. `timeout_s` is also the socket timeout of each read and write; it is above 0 and at most 3600 s. A name lookup or TCP connect still in progress when the deadline passes is not interrupted; the attempt ends as soon as it returns (the connect waits at most `timeout_s` for each address). On Windows a cut read ends when the next byte arrives; if the server goes silent instead, the socket timeout ends it, so one attempt can take up to about twice `timeout_s` there.

The transport speaks HTTPS only, verifies certificates, follows no redirect (a 3xx is an `UnexpectedResponse`), and reads at most 8 MiB of response, or 128 MiB of a rollout export page (a larger one is an `UnexpectedResponse`). Anything else that goes wrong inside the transport is a `TransportError`: no exception from `urllib` or `http.client`, whose text could hold a header, reaches the caller.

The default transport honours `HTTPS_PROXY` and `NO_PROXY` (and, on macOS, the system proxy settings). Through a proxy the key travels only inside the TLS tunnel: the proxy sees `CONNECT api.jevlin.ai:443`, never the `Authorization` header, and the certificate is still checked against the Jevlin host (a TLS-intercepting proxy needs a certificate authority the system trusts). With `allow_loopback=True`, for a local stub, no proxy is used.

`UrllibTransport(opener=...)` accepts any opener, as a test seam. An injected opener carries its own TLS settings and its own deadline: the checks above and the per-attempt timer cover only the transport's built-in opener.

## Limits

The service sets its own limits on each project: a rate, spend caps, and a shared rate for dated calls. Past one, a call gets a `429` with a `Retry-After`, which the client waits out as above, or a `402`, an `AuthError` that waiting does not fix. [Limits, keys and headers](https://docs.jevlin.ai/api/limits-and-keys) has them. To cap a run's calls and spend on your side as well, or to space its calls, see [Limits for a run](run-keys.md#limits-for-a-run-jevlinrl).
