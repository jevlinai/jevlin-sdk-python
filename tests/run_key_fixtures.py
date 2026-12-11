"""Run-key fixtures. Run keys are beta-only today, so these tests run offline: nothing here was recorded, and
every body is hand-written from the service's documented behaviour. Placeholders only; the keys are made-up
sentinels, each written in two parts so no line holds a key shape."""
import json
import re
from collections.abc import Mapping
from typing import Any

from jevlin import Client, HttpResponse, RetryPolicy, Secret
from tests.fakes import BASE_URL, CUTOFF, Call, FakeSleep, FakeTransport

MINTING = "sr-" + "SENTINELMINTING-77b2e1aa90"  # the key that mints (holds keys:mint)
MINTED = "sr-" + "SENTINELMINTED-0f3a9c51d2"  # the run key a 201 hands back
LEAK_1 = "sr-" + "SENTINELLEAK-1"  # a key echoed in an error message
LEAK_2 = "sr-" + "SENTINELLEAK-2"  # a key that wrongly appears in a listing
ALL_KEYS = (MINTING, MINTED, LEAK_1, LEAK_2)

# the service issues UUIDs as run key ids: a placeholder of that shape
RUN_KEY_ID = "00000000-0000-4000-8000-000000000001"
EXPIRES = "2026-12-21T00:00:00Z"
CREATED = "2026-12-10T00:00:00Z"
PARENT_ID = "key_example0"
RUN_KEYS_URL = BASE_URL + "/v1/run-keys"

# the mint request, every field set (scopes, group_id and label are optional)
MINT_ARGS: dict[str, Any] = {
    "as_of": CUTOFF,
    "expires_at": EXPIRES,
    "budget": {"searches": 200, "reads": 100, "spend_micros": 2000000},
    "scopes": ["search", "read"],
    "group_id": "step-412",
    "label": "run 7",
}
MINT_REQUEST: dict[str, object] = {
    "as_of": "2026-03-01T00:00:00Z",
    "expires_at": "2026-12-21T00:00:00Z",
    "budget": {"searches": 200, "reads": 100, "spend_micros": 2000000},
    "scopes": ["search", "read"],
    "group_id": "step-412",
    "label": "run 7",
}


def run_key_entry(run_key_id: str = RUN_KEY_ID, /, **changes: object) -> dict[str, object]:
    """One run key as the service describes it, without its secret.
    the 201's fields, and a listing holds "the same, never key"."""
    entry: dict[str, object] = {
        "id": run_key_id,
        "as_of": "2026-03-01T00:00:00Z",
        "budget": {"searches": 200, "reads": 100, "spend_micros": 2000000},
        "used": {"searches": 0, "reads": 0, "spend_micros": 0},
        "scopes": ["search", "read"],
        "group_id": "step-412",
        "label": "run 7",
        "parent_key_id": PARENT_ID,
        "created_at": CREATED,
        "expires_at": EXPIRES,
        "active": True,
    }
    entry.update(changes)
    return entry


def created_body(key: object = MINTED, run_key_id: str = RUN_KEY_ID, **changes: object) -> dict[str, object]:
    """the 201, which holds the secret "this once"."""
    body = run_key_entry(run_key_id, **changes)
    body["key"] = key
    return body


def respond(status: int, obj: Mapping[str, object] | None = None, headers: Mapping[str, str] | None = None) -> HttpResponse:
    body = b"" if obj is None else json.dumps(obj).encode()
    return HttpResponse(status=status, body=body, seconds=0.01, headers=dict(headers or {}))


def created(key: object = MINTED, run_key_id: str = RUN_KEY_ID, **changes: object) -> HttpResponse:
    """`201` on a mint."""
    return respond(201, created_body(key, run_key_id, **changes))


def echo_created(call: Call) -> HttpResponse:
    """the 201 for the request in `call`, describing exactly the key it asked for (a budget
    field not sent is null; scopes and group_id not sent are the service's defaults)."""
    sent = call.json()
    budget = {name: sent["budget"].get(name) for name in ("searches", "reads", "spend_micros")}
    changes: dict[str, Any] = {"as_of": sent["as_of"], "expires_at": sent["expires_at"], "budget": budget}
    for name in ("scopes", "group_id", "label"):
        if name in sent:
            changes[name] = sent[name]
    return created(**changes)


def listing(*entries: dict[str, object]) -> HttpResponse:
    """`200 {"run_keys": [...]}`, newest first."""
    return respond(200, {"run_keys": list(entries)})


def revoked(run_key_id: str = RUN_KEY_ID) -> HttpResponse:
    """`200 {"id", "revoked": true}`."""
    return respond(200, {"id": run_key_id, "revoked": True})


def error(
    status: int, code: str, message: str | None = None, headers: Mapping[str, str] | None = None
) -> HttpResponse:
    """An error body as the service gives it: a code, a message, a request id."""
    body: dict[str, object] = {"error": "synthetic", "code": code, "request_id": "req-rk-0001"}
    if message is not None:
        body["message"] = message
    return respond(status, body, headers)


# the run-key routes' shared codes, their own, and the service's:
# (status, code, the client's class name for it)
MINT_ERROR_ROWS: tuple[tuple[int, str, str], ...] = (
    (403, "scope", "AuthError"),  # a key without keys:mint
    (400, "as_of_invalid", "RequestRefused"),  # the mint's as_of
    (400, "as_of_out_of_range", "RequestRefused"),
    (400, "invalid_request", "RequestRefused"),  # another field
    (400, "malformed_json", "RequestRefused"),
    (404, "unknown_route", "RequestRefused"),  # a deployment without run keys
    (409, "run_keys_limit", "RequestRefused"),
    (403, "pinned_key_dated_only", "AuthError"),  # a run key on the run-key routes
    (401, "bad_key", "AuthError"),  # a revoked or expired key
)
# reload_failed ("a minted key the service could not load is revoked and its secret not shown") and paused (the
# pause refuses a mint): nothing was minted
NOT_MINTED_ROWS: tuple[tuple[int, str], ...] = ((502, "reload_failed"), (503, "paused"))
# any other 5xx: a key may have been minted
MAYBE_MINTED_ROWS: tuple[tuple[int, str], ...] = ((500, "internal"), (502, "bad_gateway"), (503, "ledger_unavailable"), (504, "timeout"))


def mint_client(transport: FakeTransport, sleep: FakeSleep | None = None, retry: RetryPolicy | None = None, **kwargs: Any) -> Client:
    """A client holding the minting sentinel."""
    return Client(
        BASE_URL,
        Secret(MINTING),
        transport=transport,
        sleep=sleep if sleep is not None else FakeSleep(),
        retry=retry,
        **kwargs,
    )


def leaked(text: str, keys: tuple[str, ...] = ALL_KEYS) -> list[str]:
    """Each key whose full text, first 8 or last 4 characters occur in `text` (object addresses removed)."""
    cleaned = re.sub(r"0x[0-9a-fA-F]+", "", text)
    return [k for k in keys if k in cleaned or k[:8] in cleaned or k[-4:] in cleaned]
