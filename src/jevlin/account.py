"""The account, its spend limits and the fast presets: `client.account()`, `client.limits` and `client.fast_sets()`.

These routes spend nothing, so they take no limiter slot, no gate and no date guard. The shapes follow the API's
OpenAPI contract: `/v1/account` (GET), `/v1/limits` (GET, POST) and `/v1/fast-sets` (GET).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .rollouts import _int, _mapping, _maps, _str_or_none, _strings

if TYPE_CHECKING:
    from .client import Client

ACCOUNT_PATH = "/v1/account"
LIMITS_PATH = "/v1/limits"
FAST_SETS_PATH = "/v1/fast-sets"
_ROUTES: dict[str, tuple[str, ...]] = {
    ACCOUNT_PATH: ("GET",),
    LIMITS_PATH: ("GET", "POST"),
    FAST_SETS_PATH: ("GET",),
}


def account_route_methods(path: str) -> tuple[str, ...] | None:
    """The methods an account, limits or fast-sets route takes, or None if `path` is not one."""
    return _ROUTES.get(path)


@dataclass(frozen=True, slots=True)
class Account:
    """`GET /v1/account`: the calling key and its account. `key`, `rate`, `spend`, `caps` and `retention` are the
    service's objects as sent; `key` describes the key and never holds its secret. The credit balance is not here:
    `console_url` is where it is."""

    tenant_id: str
    key: Mapping[str, object]
    rate: Mapping[str, object]
    spend: Mapping[str, object]
    caps: Mapping[str, object]
    retention: Mapping[str, object]
    tiers_allowed: tuple[str, ...]
    default_tier: str
    console_url: str
    request_id: str | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "Account":
        return cls(
            tenant_id=_str_or_none(wire.get("tenant_id")) or "",
            key=_mapping(wire.get("key")),
            rate=_mapping(wire.get("rate")),
            spend=_mapping(wire.get("spend")),
            caps=_mapping(wire.get("caps")),
            retention=_mapping(wire.get("retention")),
            tiers_allowed=_strings(wire.get("tiers_allowed")),
            default_tier=_str_or_none(wire.get("default_tier")) or "",
            console_url=_str_or_none(wire.get("console_url")) or "",
            request_id=request_id,
            raw=wire,
        )


@dataclass(frozen=True, slots=True)
class LimitsState:
    """`GET` and `POST /v1/limits`: the project's own spend caps in micro-dollars (`limits`; 0 is uncapped) and
    its spend `today`, this `week` and this `month`, each as sent."""

    tenant_id: str
    limits: Mapping[str, object]
    today: Mapping[str, object]
    week: Mapping[str, object]
    month: Mapping[str, object]
    request_id: str | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "LimitsState":
        return cls(
            tenant_id=_str_or_none(wire.get("tenant_id")) or "",
            limits=_mapping(wire.get("limits")),
            today=_mapping(wire.get("today")),
            week=_mapping(wire.get("week")),
            month=_mapping(wire.get("month")),
            request_id=request_id,
            raw=wire,
        )


@dataclass(frozen=True, slots=True)
class FastSet:
    """One fast preset: its arms, and the service's estimate (not a charge) for one search of it."""

    name: str
    providers: tuple[str, ...]
    estimated_cost_micros: int
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object]) -> "FastSet":
        return cls(
            name=_str_or_none(wire.get("name")) or "",
            providers=_strings(wire.get("providers")),
            estimated_cost_micros=_int(wire.get("estimated_cost_micros")),
            raw=wire,
        )


@dataclass(frozen=True, slots=True)
class FastSets:
    """`GET /v1/fast-sets`: the presets the service offers and the name of the default (empty when it names
    none)."""

    default: str
    sets: tuple[FastSet, ...]
    request_id: str | None
    raw: Mapping[str, object]

    @classmethod
    def from_wire(cls, wire: Mapping[str, object], *, request_id: str | None = None) -> "FastSets":
        return cls(
            default=_str_or_none(wire.get("default")) or "",
            sets=tuple(FastSet.from_wire(s) for s in _maps(wire.get("sets"))),
            request_id=request_id,
            raw=wire,
        )


def get_account(client: "Client") -> Account:
    """`Client.account`."""
    reply = client._send("GET", ACCOUNT_PATH, None)
    return Account.from_wire(reply.body, request_id=reply.request_id)


def get_fast_sets(client: "Client") -> FastSets:
    """`Client.fast_sets`."""
    reply = client._send("GET", FAST_SETS_PATH, None)
    return FastSets.from_wire(reply.body, request_id=reply.request_id)


class Limits:
    """`client.limits`: the project's own spend caps. Neither call spends anything."""

    __slots__ = ("_client",)

    def __init__(self, client: "Client") -> None:
        self._client = client

    def __repr__(self) -> str:
        return f"Limits({self._client!r})"

    def get(self) -> LimitsState:
        """`GET /v1/limits` (key scope `read`)."""
        reply = self._client._send("GET", LIMITS_PATH, None)
        return LimitsState.from_wire(reply.body, request_id=reply.request_id)

    def set(
        self,
        *,
        daily_micros: int | None = None,
        weekly_micros: int | None = None,
        monthly_micros: int | None = None,
    ) -> LimitsState:
        """`POST /v1/limits` (key scope `limits`): set the caps named, in micro-dollars. A window left out is not
        sent and stays as it is; 0 clears that window's cap. At least one window is required. The service refuses
        a pinned run key (`403 pinned_key_dated_only`).

        A `ServerError` with the code `reload_failed` (502) means the caps were saved, and are not yet in
        force."""
        body: dict[str, object] = {}
        for name, value in (
            ("daily_micros", daily_micros),
            ("weekly_micros", weekly_micros),
            ("monthly_micros", monthly_micros),
        ):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} is an integer of 0 or more")
            body[name] = value
        if not body:
            raise ValueError("name at least one of daily_micros, weekly_micros and monthly_micros")
        reply = self._client._send("POST", LIMITS_PATH, body)
        return LimitsState.from_wire(reply.body, request_id=reply.request_id)
