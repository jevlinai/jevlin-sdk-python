"""RunBudget: in-memory caps on one process's calls and spend, as the client's gate."""
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from ..errors import CallCapReached, SpendCapReached
from ..types import CallRecord

_KINDS = ("search", "read")


def _cap(name: str, value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be None or a non-negative int")
    return value


@dataclass(frozen=True, slots=True)
class BudgetUsage:
    """A snapshot of a `RunBudget`: calls counted, micros charged, and what calls in flight hold. Counts only:
    no key, no query. `overrun_micros` (with a spend cap) sums what reported charges came to above the worst case
    reserved for them: anything but 0 means a `worst_case_micros` bound was not a real upper bound."""

    searches: int
    reads: int
    spent_micros: int
    in_flight_searches: int
    in_flight_reads: int
    in_flight_micros: int
    overrun_micros: int = 0


class RunBudget:
    """Caps on calls and spend for one process, as a `Client(gate=...)`. Thread-safe; nothing persisted.

    `before(kind)` runs before each attempt. It raises `CallCapReached` when the calls counted plus those in
    flight plus this one would pass the cap for `kind`, and `SpendCapReached` when the micros charged plus what
    calls in flight hold plus `worst_case_micros[kind]` would pass `max_spend_micros`. Otherwise it reserves the
    call (a count and its worst case) until `after`.

    `after(record)` releases that reservation, then counts the attempt unless it was a cache hit or a 4xx (a 5xx
    or no response counts: it may have been served). It adds `record.cost_micros` to spend when that is an int
    >= 0; a counted attempt with no such cost (no response, a 5xx, any answer that reports none) adds
    `worst_case_micros[kind]` instead, since it may have been charged.

    Caps are None (no cap) or an int >= 0; 0 allows no call. `worst_case_micros` ("search", "read") comes from
    you: the package ships no prices. With `max_spend_micros` set it must give a positive int for every kind
    whose call cap is not 0 (else a ValueError: no zero default), and each must be a real upper bound on one
    attempt's charge. A charge above its reservation is still added in full, summed in
    `snapshot().overrun_micros`, and once spend reaches the cap every further call is refused.

    This is a client-side guard, only as good as its bounds. The hard cap is the service-side budget on a pinned
    run key; the client's count also differs from it (the service counts a cache hit as a search).

    The lock guards only reserve, release and count; it is never held across a call or a sleep, and no method
    does I/O.
    """

    def __init__(
        self,
        max_searches: int | None = None,
        max_reads: int | None = None,
        max_spend_micros: int | None = None,
        worst_case_micros: Mapping[str, int] | None = None,
    ) -> None:
        self._caps = MappingProxyType({"search": _cap("max_searches", max_searches), "read": _cap("max_reads", max_reads)})
        self._max_spend = _cap("max_spend_micros", max_spend_micros)
        worst = {"search": 0, "read": 0}
        if worst_case_micros is not None:
            if not isinstance(worst_case_micros, Mapping):
                raise ValueError("worst_case_micros is a mapping of search and read")
            for kind, value in worst_case_micros.items():
                if kind not in _KINDS:
                    raise ValueError("worst_case_micros has a kind other than search and read")
                checked = _cap("worst_case_micros", value)
                if checked is None:
                    raise ValueError("worst_case_micros values must be non-negative ints")
                worst[kind] = checked
        if self._max_spend is not None:
            given: Mapping[str, object] = worst_case_micros if worst_case_micros is not None else {}
            for kind in _KINDS:
                if self._caps[kind] != 0 and not (isinstance(given.get(kind), int) and worst[kind] > 0):
                    raise ValueError(
                        "with max_spend_micros, worst_case_micros must give a positive int for search and read "
                        "(a kind whose call cap is 0 may be left out)"
                    )
        self._worst = MappingProxyType(worst)
        self._lock = threading.Lock()
        self._used = {"search": 0, "read": 0}
        self._in_flight = {"search": 0, "read": 0}
        self._in_flight_micros = 0
        self._spent = 0
        self._overrun = 0

    def __repr__(self) -> str:
        return f"RunBudget(max_searches={self._caps['search']}, max_reads={self._caps['read']}, max_spend_micros={self._max_spend})"

    def before(self, kind: str) -> None:
        """Reserve one `kind` call, or raise `CallCapReached` / `SpendCapReached` (nothing is reserved then)."""
        if kind not in _KINDS:
            raise ValueError("kind is search or read")
        cap = self._caps[kind]
        worst = self._worst[kind]
        with self._lock:
            held = self._used[kind] + self._in_flight[kind]
            if cap is not None and held + 1 > cap:
                raise CallCapReached(kind, held, cap)
            spent = self._spent + self._in_flight_micros
            if self._max_spend is not None and (self._spent >= self._max_spend or spent + worst > self._max_spend):
                raise SpendCapReached(spent, worst, self._max_spend)
            self._in_flight[kind] += 1
            self._in_flight_micros += worst

    def after(self, record: CallRecord) -> None:
        """Release the reservation `before` made for `record.kind`, then count the attempt. An `after` with no
        reservation for that kind is a ValueError (the client always pairs the two)."""
        kind = record.kind
        if kind not in _KINDS:
            raise ValueError("kind is search or read")
        with self._lock:
            if self._in_flight[kind] <= 0:
                raise ValueError("after without a reservation from before")
            self._in_flight[kind] -= 1
            self._in_flight_micros -= self._worst[kind]
            status = record.http_status
            refused = status is not None and 400 <= status < 500
            counted = record.cache_hit is not True and not refused
            if counted:
                self._used[kind] += 1
            cost = record.cost_micros
            if isinstance(cost, int) and not isinstance(cost, bool) and cost >= 0:
                self._spent += cost
                if self._max_spend is not None and cost > self._worst[kind]:
                    self._overrun += cost - self._worst[kind]  # the bound was not real: the charge still counts
            elif counted:
                self._spent += self._worst[kind]  # it may have been charged, and nothing says how much

    def snapshot(self) -> BudgetUsage:
        """The counts now."""
        with self._lock:
            return BudgetUsage(
                searches=self._used["search"],
                reads=self._used["read"],
                spent_micros=self._spent,
                in_flight_searches=self._in_flight["search"],
                in_flight_reads=self._in_flight["read"],
                in_flight_micros=self._in_flight_micros,
                overrun_micros=self._overrun,
            )
