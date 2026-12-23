"""AsyncClient: the client's calls as coroutines, run on worker threads.

There is no async transport. Each call runs the synchronous `Client` method in a thread of this client's own pool
of `max_concurrency` threads (never the event loop's default executor), so at most `max_concurrency` calls of one
`AsyncClient` are in flight at a time. The limiter, the gate (a `RunBudget`) and the cutoff guard see every call
as they do on the synchronous client; they are thread-safe, and this class keeps no state of its own beyond its
pool.

Cancellation: cancelling the task that awaits a call does not stop its HTTP request. A call that has started runs
to its end in its thread; its result is dropped, and the gate still records the attempt. A cancelled call may still
be charged. A call still waiting for a free thread when it is cancelled is never sent.
"""
import asyncio
import builtins
import concurrent.futures
import datetime as dt
import functools
import os
import time
from collections.abc import Callable, Mapping, Sequence
from types import TracebackType
from typing import Any, TypeVar

from .account import Account, FastSets, LimitsState
from .client import DEFAULT_BASE_URL, Client, Gate, Limiter
from .guard import DatedGuard
from .keys import Secret
from .retry import RetryPolicy
from .rollouts import (
    ManagedRollout,
    OutcomesDeleted,
    OutcomeStored,
    RolloutExportPage,
    RolloutSummary,
    SearchProvider,
)
from .run_keys import KeyBudget, MintResult, RunKeyInfo
from .traces import FeedbackEvent, Trace, TracePage
from .transport import Transport
from .types import FetchResult, SearchResult

_T = TypeVar("_T")
MAX_CONCURRENCY = 64
_CLOSED = "AsyncClient is closed"


def _concurrency(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_CONCURRENCY:
        raise ValueError("max_concurrency must be an int from 1 to 64")
    return value


class AsyncClient:
    """The client's calls as coroutines: `search`, `fetch`, `feedback`, `account`, `fast_sets`, and those of
    `rollouts`, `run_keys`, `traces` and `limits`, each with the parameters of the synchronous method.

    `AsyncClient` takes `Client`'s parameters, with the same defaults (`base_url=DEFAULT_BASE_URL`, `key=None` for
    the `JEVLIN_API_KEY` variable), and builds one `Client` from them; `AsyncClient.from_client(client)` wraps one
    you built. `max_concurrency` (an int from 1 to 64) is the size of this client's thread pool: the most calls it
    has in flight at once. It is per client: the service's fair share and its `Retry-After` still decide the real
    rate.

    Close it with `await aclose()` or `async with`: closing waits for the calls in flight to end, and a call after
    closing is a `RuntimeError`. A cancelled call may still be charged (see the module's docstring).
    """

    _client: Client
    _executor: concurrent.futures.ThreadPoolExecutor
    _max_concurrency: int
    _closed: bool

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        key: Secret | None = None,
        *,
        max_concurrency: int = 8,
        transport: Transport | None = None,
        limiter: Limiter | None = None,
        gate: Gate | None = None,
        sleep: Callable[[float], None] = time.sleep,
        timeout_s: float = 90,
        retry: RetryPolicy | None = None,
        pinned_as_of: dt.datetime | str | None = None,
        allow_custom_base_url: bool = False,
        allow_loopback: bool = False,
    ) -> None:
        if key is not None and not isinstance(key, Secret):
            del key  # a key passed as a str stays out of the raising frame (as in Client)
            raise ValueError("key must be a Secret (see KeySource.from_file and KeySource.from_env)")
        workers = _concurrency(max_concurrency)
        client = Client(
            base_url,
            key,
            transport=transport,
            limiter=limiter,
            gate=gate,
            sleep=sleep,
            timeout_s=timeout_s,
            retry=retry,
            pinned_as_of=pinned_as_of,
            allow_custom_base_url=allow_custom_base_url,
            allow_loopback=allow_loopback,
        )
        self._setup(client, workers)

    @classmethod
    def from_client(cls, client: Client, *, max_concurrency: int = 8) -> "AsyncClient":
        """An AsyncClient that runs `client`'s calls. `client` is shared, not copied: its limiter, gate and pin
        apply to calls made through either."""
        workers = _concurrency(max_concurrency)
        if not isinstance(client, Client):
            raise ValueError("client must be a jevlin Client")
        self = cls.__new__(cls)
        self._setup(client, workers)
        return self

    def _setup(self, client: Client, workers: int) -> None:
        self._client = client
        self._max_concurrency = workers
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="jevlin")
        self._closed = False

    def __repr__(self) -> str:
        client = getattr(self, "_client", None)
        return f"AsyncClient({client!r}, max_concurrency={getattr(self, '_max_concurrency', None)})"

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    @property
    def closed(self) -> bool:
        return self._closed

    async def _run(self, fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
        """`fn(*args, **kwargs)` in this client's pool. Nothing between the closed check and the submission
        awaits, so a call on a closed client is never queued."""
        if self._closed:
            raise RuntimeError(_CLOSED)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, functools.partial(fn, *args, **kwargs))

    # ------------------------------------------------------------------ the calls

    async def search(
        self,
        query: str,
        *,
        as_of: dt.datetime | str | None = None,
        undated: str | None = None,
        tier: str | None = None,
        providers: Sequence[str] | None = None,
        max_results: int | None = None,
        rollout: Mapping[str, str] | None = None,
        view: str | None = None,
        use: str | None = None,
        guard: DatedGuard | None = None,
        rollout_handle: str | None = None,
        tool_id: str | None = None,
    ) -> SearchResult:
        """`Client.search`, in this client's pool."""
        return await self._run(
            self._client.search,
            query,
            as_of=as_of,
            undated=undated,
            tier=tier,
            providers=providers,
            max_results=max_results,
            rollout=rollout,
            view=view,
            use=use,
            guard=guard,
            rollout_handle=rollout_handle,
            tool_id=tool_id,
        )

    async def fetch(
        self,
        pages: Sequence[str],
        *,
        as_of: dt.datetime | str | None = None,
        max_chars: int | None = None,
        offset: int | None = None,
        rollout: Mapping[str, str] | None = None,
        use: str | None = None,
        guard: DatedGuard | None = None,
        rollout_handle: str | None = None,
        tool_id: str | None = None,
    ) -> FetchResult:
        """`Client.fetch`, in this client's pool."""
        return await self._run(
            self._client.fetch,
            pages,
            as_of=as_of,
            max_chars=max_chars,
            offset=offset,
            rollout=rollout,
            use=use,
            guard=guard,
            rollout_handle=rollout_handle,
            tool_id=tool_id,
        )

    async def account(self) -> Account:
        """`Client.account`, in this client's pool."""
        return await self._run(self._client.account)

    async def fast_sets(self) -> FastSets:
        """`Client.fast_sets`, in this client's pool."""
        return await self._run(self._client.fast_sets)

    async def feedback(self, trace_id: str, events: Sequence[FeedbackEvent | Mapping[str, str | None]]) -> None:
        """`Client.feedback`, in this client's pool."""
        return await self._run(self._client.feedback, trace_id, events)

    @property
    def traces(self) -> "AsyncTraces":
        """Your stored requests as coroutines (see `Client.traces`). No date guard covers them."""
        return AsyncTraces(self)

    @property
    def limits(self) -> "AsyncLimits":
        """The project's own spend caps as coroutines (see `Client.limits`)."""
        return AsyncLimits(self)

    @property
    def rollouts(self) -> "AsyncRollouts":
        """Outcomes, summary, export and managed rollouts as coroutines (see `Client.rollouts`)."""
        return AsyncRollouts(self)

    @property
    def run_keys(self) -> "AsyncRunKeys":
        """Pinned run keys: `await mint(...)`, `await list()`, `await revoke(id)` (see `Client.run_keys`)."""
        return AsyncRunKeys(self)

    # ------------------------------------------------------------------ closing

    async def aclose(self) -> None:
        """Refuse new calls, then wait for the calls in flight to end. The pool's `shutdown(wait=True)` runs in
        another thread, so the event loop is not blocked. Calling it again is safe."""
        self._closed = True
        await asyncio.to_thread(self._executor.shutdown, True)

    async def __aenter__(self) -> "AsyncClient":
        if self._closed:
            raise RuntimeError(_CLOSED)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()


class AsyncRunKeys:
    """`AsyncClient.run_keys`: `RunKeys`' calls as coroutines, in the client's pool.

    A cancelled `mint` still runs to its end: with `secret_file` the key is written there; with
    `return_secret=True` the minted key is dropped with the result, so revoke it (find its id with `list()`)."""

    __slots__ = ("_owner",)

    def __init__(self, owner: AsyncClient) -> None:
        self._owner = owner

    def __repr__(self) -> str:
        return f"AsyncRunKeys({self._owner!r})"

    async def mint(
        self,
        *,
        as_of: dt.datetime | str,
        expires_at: dt.datetime | str,
        budget: KeyBudget | Mapping[str, int],
        scopes: Sequence[str] | None = None,
        group_id: str | None = None,
        label: str | None = None,
        secret_file: str | os.PathLike[str] | None = None,
        return_secret: bool = False,
    ) -> MintResult:
        """`RunKeys.mint`, in the client's pool."""
        return await self._owner._run(
            self._owner._client.run_keys.mint,
            as_of=as_of,
            expires_at=expires_at,
            budget=budget,
            scopes=scopes,
            group_id=group_id,
            label=label,
            secret_file=secret_file,
            return_secret=return_secret,
        )

    async def list(self) -> builtins.list[RunKeyInfo]:
        """`RunKeys.list`, in the client's pool."""
        return await self._owner._run(self._owner._client.run_keys.list)

    async def revoke(self, run_key_id: str) -> str:
        """`RunKeys.revoke`, in the client's pool."""
        return await self._owner._run(self._owner._client.run_keys.revoke, run_key_id)


class AsyncRollouts:
    """`AsyncClient.rollouts`: `Rollouts`' calls as coroutines, in the client's pool."""

    __slots__ = ("_owner",)

    def __init__(self, owner: AsyncClient) -> None:
        self._owner = owner

    def __repr__(self) -> str:
        return f"AsyncRollouts({self._owner!r})"

    async def put_outcome(
        self,
        *,
        question_id: str,
        rollout_id: str,
        answer: object,
        outcome: object,
        group_id: str | None = None,
        reward: float | None = None,
        resolved_at: dt.datetime | str | None = None,
        rollout_handle: str | None = None,
        tool_id: str | None = None,
    ) -> OutcomeStored:
        """`Rollouts.put_outcome`, in the client's pool."""
        return await self._owner._run(
            self._owner._client.rollouts.put_outcome,
            question_id=question_id,
            rollout_id=rollout_id,
            answer=answer,
            outcome=outcome,
            group_id=group_id,
            reward=reward,
            resolved_at=resolved_at,
            rollout_handle=rollout_handle,
            tool_id=tool_id,
        )

    async def delete_outcomes(
        self, *, question_id: str | None = None, rollout_id: str | None = None, group_id: str | None = None
    ) -> OutcomesDeleted:
        """`Rollouts.delete_outcomes`, in the client's pool."""
        return await self._owner._run(
            self._owner._client.rollouts.delete_outcomes,
            question_id=question_id,
            rollout_id=rollout_id,
            group_id=group_id,
        )

    async def summary(
        self,
        *,
        question_id: str | None = None,
        group_id: str | None = None,
        since: dt.datetime | str | None = None,
        until: dt.datetime | str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
        view: str | None = None,
        rollout_handle: str | None = None,
        run_key: str | None = None,
    ) -> RolloutSummary:
        """`Rollouts.summary`, in the client's pool."""
        return await self._owner._run(
            self._owner._client.rollouts.summary,
            question_id=question_id,
            group_id=group_id,
            since=since,
            until=until,
            cursor=cursor,
            limit=limit,
            view=view,
            rollout_handle=rollout_handle,
            run_key=run_key,
        )

    async def export(
        self,
        *,
        question_id: str | None = None,
        group_id: str | None = None,
        rollout_id: str | None = None,
        since: dt.datetime | str | None = None,
        until: dt.datetime | str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
        view: str | None = None,
        rollout_handle: str | None = None,
    ) -> RolloutExportPage:
        """`Rollouts.export`, in the client's pool. No date guard checks its documents."""
        return await self._owner._run(
            self._owner._client.rollouts.export,
            question_id=question_id,
            group_id=group_id,
            rollout_id=rollout_id,
            since=since,
            until=until,
            cursor=cursor,
            limit=limit,
            view=view,
            rollout_handle=rollout_handle,
        )

    async def create_managed(
        self,
        *,
        question_id: str,
        rollout_id: str,
        arm: str,
        as_of: dt.datetime | str,
        max_searches: int,
        max_reads: int,
        group_id: str | None = None,
        search_provider: SearchProvider | None = None,
    ) -> ManagedRollout:
        """`Rollouts.create_managed`, in the client's pool."""
        return await self._owner._run(
            self._owner._client.rollouts.create_managed,
            question_id=question_id,
            rollout_id=rollout_id,
            arm=arm,
            as_of=as_of,
            max_searches=max_searches,
            max_reads=max_reads,
            group_id=group_id,
            search_provider=search_provider,
        )

    async def delete_managed(self, rollout_handle: str) -> None:
        """`Rollouts.delete_managed`, in the client's pool."""
        return await self._owner._run(self._owner._client.rollouts.delete_managed, rollout_handle)


class AsyncTraces:
    """`AsyncClient.traces`: `Traces`' calls as coroutines, in the client's pool."""

    __slots__ = ("_owner",)

    def __init__(self, owner: AsyncClient) -> None:
        self._owner = owner

    def __repr__(self) -> str:
        return f"AsyncTraces({self._owner!r})"

    async def list(
        self,
        *,
        limit: int | None = None,
        before: dt.datetime | str | None = None,
        since: dt.datetime | str | None = None,
        until: dt.datetime | str | None = None,
    ) -> TracePage:
        """`Traces.list`, in the client's pool."""
        return await self._owner._run(
            self._owner._client.traces.list, limit=limit, before=before, since=since, until=until
        )

    async def get(self, trace_id: str) -> Trace:
        """`Traces.get`, in the client's pool. No date guard checks the stored answer."""
        return await self._owner._run(self._owner._client.traces.get, trace_id)


class AsyncLimits:
    """`AsyncClient.limits`: `Limits`' calls as coroutines, in the client's pool."""

    __slots__ = ("_owner",)

    def __init__(self, owner: AsyncClient) -> None:
        self._owner = owner

    def __repr__(self) -> str:
        return f"AsyncLimits({self._owner!r})"

    async def get(self) -> LimitsState:
        """`Limits.get`, in the client's pool."""
        return await self._owner._run(self._owner._client.limits.get)

    async def set(
        self,
        *,
        daily_micros: int | None = None,
        weekly_micros: int | None = None,
        monthly_micros: int | None = None,
    ) -> LimitsState:
        """`Limits.set`, in the client's pool."""
        return await self._owner._run(
            self._owner._client.limits.set,
            daily_micros=daily_micros,
            weekly_micros=weekly_micros,
            monthly_micros=monthly_micros,
        )
