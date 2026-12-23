# Async

`AsyncClient` runs the client's calls as coroutines, for code on an event loop.

```python
import asyncio
from jevlin import AsyncClient

async def main() -> None:
    async with AsyncClient(max_concurrency=8) as client:  # the key in JEVLIN_API_KEY, as for Client()
        queries = ("example query one", "example query two")
        results = await asyncio.gather(*(client.search(q, as_of="2026-03-01T00:00:00Z") for q in queries))

asyncio.run(main())
```

`AsyncClient` takes `Client`'s parameters, with the same defaults (`base_url=DEFAULT_BASE_URL`, `key=None` for `JEVLIN_API_KEY`), and one more, `max_concurrency=8`; it builds one `Client` from them. `AsyncClient.from_client(client)` wraps one you built. `search`, `fetch`, `feedback`, `account`, `fast_sets` and the calls of `rollouts`, `run_keys`, `traces` and `limits` are coroutines with the synchronous methods' parameters. There is no async transport: each call runs the synchronous method in a thread of the client's own pool, never the event loop's default executor. The cutoff guard, the retries (their waits block a pool thread, not the loop), a limiter and a `RunBudget` gate work as they do on `Client`.

- **`max_concurrency`** (an int from 1 to 64, 8 by default) is the size of the client's pool: at most that many of its calls are in flight at once. It is per client, not per process or account. The service's fair share and its `Retry-After` still decide the real rate; for now, more concurrency than one client's means more clients, each with its own pool. A client given an `AccountLimiter` still runs one call per bucket at a time: the limiter, not the pool, bounds it.
- **Cancellation.** Cancelling a task that awaits a call does not stop its HTTP request: a call that has started runs to its end in its thread, its result is dropped, and the gate (a `RunBudget`) still records it. **A cancelled call may still be charged.** A call still waiting for a free thread when it is cancelled is never sent. A cancelled `run_keys.mint` that has started still mints: with `return_secret=True` the secret is dropped with the result, so revoke the key (find its id with `run_keys.list()`).
- **Closing.** `await client.aclose()`, or leaving `async with`, refuses new calls (`RuntimeError("AsyncClient is closed")`) and waits for the calls in flight to end, in another thread, so the loop is not blocked.
