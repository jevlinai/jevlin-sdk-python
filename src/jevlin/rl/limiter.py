"""AccountLimiter: courtesy spacing between calls of one process, one bucket at a time."""
import contextlib
import math
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator

BUCKETS = ("search", "read")
MIN_INTERVAL_S = 1.0
MAX_INTERVAL_S = 3600.0
MAX_WAITS_KEPT = 1000


class AccountLimiter:
    """Spaces calls within one process: in each bucket ("search", "read") a call starts only `min_interval_s`
    after the previous call in that bucket finished.

    It **serializes** calls: the bucket's lock is held for the whole call, so one call per bucket is in flight in
    the process at a time, and a waiting thread sleeps inside `slot`, under that lock. It is opt-in: a `Client`
    uses it only when given `limiter=`, and many rollouts run at once would queue behind it. Create one per
    process and pass it to every client that should share it; there is no global instance.

    It sees only this process. The service's own fair share and its `Retry-After` (which the client honours)
    remain the real control: this is courtesy spacing on top, not a replacement.

    `min_interval_s` is a finite number from 1 to 3600 (NaN, an infinity or a bool is a ValueError), read-only
    once the limiter is made. `waits`
    keeps the last 1000 `(bucket, seconds slept)`. `clock` and `sleep` default to `time.monotonic` and
    `time.sleep`; a sleep is bounded by `min_interval_s` (a clock that went backwards cannot make it longer).
    """

    def __init__(
        self,
        min_interval_s: float = MIN_INTERVAL_S,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if isinstance(min_interval_s, bool) or not isinstance(min_interval_s, (int, float)):
            raise ValueError("min_interval_s must be a number")
        try:
            interval = float(min_interval_s)
        except OverflowError:
            raise ValueError("min_interval_s must be finite") from None
        if not (math.isfinite(interval) and MIN_INTERVAL_S <= interval <= MAX_INTERVAL_S):
            raise ValueError("min_interval_s must be finite, from 1 to 3600")
        self._interval = interval
        self._clock = clock
        self._sleep = sleep
        self._locks = {b: threading.Lock() for b in BUCKETS}
        self._last_end = {b: -math.inf for b in BUCKETS}
        self.waits: deque[tuple[str, float]] = deque(maxlen=MAX_WAITS_KEPT)

    @property
    def min_interval_s(self) -> float:
        """The validated spacing in seconds. Read-only: a limiter's interval is fixed when it is made."""
        return self._interval

    def __repr__(self) -> str:
        return f"AccountLimiter(min_interval_s={self._interval:g})"

    @contextlib.contextmanager
    def slot(self, bucket: str) -> Iterator[None]:
        """Hold `bucket` for one call: wait out the spacing, then yield. When the block ends, by return or
        exception, the bucket's end time is set."""
        lock = self._locks.get(bucket) if isinstance(bucket, str) else None
        if lock is None:
            raise ValueError("bucket is search or read")
        interval = self._interval  # the one validated value, for the wait and its bound alike
        with lock:
            last = self._last_end[bucket]
            if math.isfinite(last):
                wait = last + interval - self._clock()
                if wait > 0:
                    slept = min(wait, interval)
                    if math.isfinite(slept) and slept > 0:
                        self._sleep(slept)
                        self.waits.append((bucket, slept))
            try:
                yield
            finally:
                self._last_end[bucket] = self._clock()
