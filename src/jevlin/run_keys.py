"""Pinned run keys: mint, list and revoke.

A pinned run key is an `sr-` key that a key holding `keys:mint` mints for one run: every call it makes is a dated
search or read at one cutoff, within budgets, until it expires. The routes spend nothing, so they take no limiter
slot and no gate.

The decisions (the mint body, reading a 201, a listing and a revocation) are plain functions with no I/O; only the
`RunKeys` methods send. The minted secret goes to exactly one place: the `secret_file` write, or the `Secret`
handed back. It is never kept on a result, put in an exception or logged.
"""
import builtins
import datetime as dt
import os
import re
import stat
import string
import traceback
import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeGuard, TypeVar

from .errors import (
    ConfigError,
    JevlinError,
    RunKeyMismatch,
    RunKeyNotRevoked,
    RunKeyWriteError,
    ServerError,
    TransportError,
    UnexpectedResponse,
)
from .keys import Secret
from .timeutil import fmt_z, parse_cutoff, parse_echo, parse_instant
from .types import TAG_RE

if TYPE_CHECKING:
    from .client import Client, Reply

RUN_KEYS_PATH = "/v1/run-keys"
# a key route's id segment as _send sees it: one escaped segment (an id is escaped with quote(id, safe="")), never a
# dot segment and never an escaped dot, slash or backslash (which a server could decode into another path)
_KEY_ROUTE_ID = re.compile(r"/v1/run-keys/(?!\.\.?$)(?!.*%(?:2[eEfF]|5[cC]))[A-Za-z0-9._%-]{1,400}")
_UNSAFE_SEGMENT = re.compile(r"\.\.?|.*%(?:2[eEfF]|5[cC]).*")
_RUN_KEY_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_BUDGET_FIELDS = ("searches", "reads", "spend_micros")
_SCOPES = ("search", "read")
_T = TypeVar("_T")
_HAS_NOFOLLOW = hasattr(os, "O_NOFOLLOW")  # POSIX; without it (Windows) no symlink refusal and no mode check
# POSIX: the secret file's directory is opened once, checked and synced by that descriptor, and the file created in it
_BY_DIR_FD = _HAS_NOFOLLOW and os.open in os.supports_dir_fd

# a mint is retried only after an answer that means nothing was minted
MINT_RETRY_STATUSES: frozenset[int] = frozenset({429})
_MINT_KEEPS: frozenset[str] = frozenset({"run_key_not_revoked"})
_NOT_MINTED = frozenset({("reload_failed", 502), ("paused", 503)})
NOT_MINTED_TEXT = "no key was minted; mint again later"
MAYBE_MINTED_TEXT = "a key may have been minted: check run_keys.list()"
NO_ID_TEXT = "a key was minted without a readable id: check run_keys.list()"
_UNCHECKED_TEXT = (
    "a key was minted and may be live: delivery stopped before its id was checked, so no DELETE was sent: "
    "check run_keys.list()"
)
_MALFORMED_REVOKED_TEXT = "a minted key's answer could not be read; the key was revoked"
_MALFORMED_KEPT_TEXT = "a minted key's answer could not be read and revoking it failed: check run_keys.list()"


# ---------------------------------------------------------------------------------------------- types


@dataclass(frozen=True, slots=True)
class KeyBudget:
    """A run key's budget or use: `searches`, `reads` and `spend_micros`. None: not set (or not sent)."""

    searches: int | None = None
    reads: int | None = None
    spend_micros: int | None = None


@dataclass(frozen=True, slots=True)
class RunKeyInfo:
    """A run key as the service describes it. There is no secret field: a listing never holds the key, and a
    mint's key is taken out of the answer before this is built."""

    id: str
    as_of: dt.datetime
    budget: KeyBudget
    used: KeyBudget
    scopes: tuple[str, ...]
    group_id: str | None
    label: str | None
    parent_key_id: str | None
    created_at: dt.datetime | None
    expires_at: dt.datetime
    active: bool


@dataclass(frozen=True, slots=True)
class MintResult:
    """What `mint` returns. `secret` is the minted key as a `Secret` with `return_secret=True`, else None (the key
    is in the `secret_file`). There is no `raw` body: the answer held the secret."""

    info: RunKeyInfo
    secret: Secret | None


# ---------------------------------------------------------------------------------------------- pure decisions


def key_route_methods(path: str) -> tuple[str, ...] | None:
    """The methods a run-key route takes, or None if `path` is not one: `/v1/run-keys` (POST, GET) and
    `/v1/run-keys/{id}` with one escaped id segment (DELETE). An id segment that is `.` or `..`, or holds `%2e`,
    `%2f` or `%5c` in any case, is a ValueError whatever the method or kind: it is never sent."""
    if path == RUN_KEYS_PATH:
        return ("POST", "GET")
    if path.startswith(RUN_KEYS_PATH + "/") and _UNSAFE_SEGMENT.fullmatch(path[len(RUN_KEYS_PATH) + 1 :]):
        raise ValueError("a run-key id segment is not a dot segment and holds no %2e, %2f or %5c")
    if _KEY_ROUTE_ID.fullmatch(path):
        return ("DELETE",)
    return None


def valid_run_key_id(value: object) -> str | None:
    """`value` if it is a run key's id: 1 to 128 of [A-Za-z0-9._:-], and not "." or ".." (a dot segment would
    name another path). Else None."""
    if isinstance(value, str) and _RUN_KEY_ID.fullmatch(value) and value not in (".", ".."):
        return value
    return None


def run_key_path(run_key_id: object) -> str:
    """`/v1/run-keys/{id}`, the id escaped. A malformed id is a ValueError that does not echo it."""
    checked = valid_run_key_id(run_key_id)
    if checked is None:
        raise ValueError("a run key id is 1 to 128 of [A-Za-z0-9._:-]")
    return f"{RUN_KEYS_PATH}/{urllib.parse.quote(checked, safe='')}"


def _expiry(value: object) -> str:
    """`expires_at` as UTC with a Z, cut to whole seconds (an expiry cut short ends earlier, never later)."""
    if isinstance(value, dt.datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("expires_at must be timezone-aware")
        try:
            return fmt_z(value.astimezone(dt.UTC))
        except (ValueError, OverflowError):
            raise ValueError("expires_at is out of range") from None
    if isinstance(value, str):
        parsed = parse_instant(value)
        if parsed is None:
            raise ValueError("expires_at must be RFC 3339 with a zone (Z or an offset)")
        return fmt_z(parsed)
    raise ValueError("expires_at must be an aware datetime or an RFC 3339 string")


def _budget_value(name: str, value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"budget {name} must be a non-negative int")
    return value


def _budget(budget: object) -> dict[str, int]:
    if isinstance(budget, KeyBudget):
        fields: dict[str, object] = {
            "searches": budget.searches,
            "reads": budget.reads,
            "spend_micros": budget.spend_micros,
        }
    elif isinstance(budget, Mapping):
        if any(k not in _BUDGET_FIELDS for k in budget):
            raise ValueError("budget has a field other than searches, reads, spend_micros")
        fields = {k: budget.get(k) for k in _BUDGET_FIELDS}
    else:
        raise ValueError("budget is a KeyBudget or a mapping")
    out: dict[str, int] = {}
    for name in _BUDGET_FIELDS:
        v = _budget_value(name, fields[name])
        if v is not None:
            out[name] = v
    if not out:
        raise ValueError("budget sets at least one of searches, reads, spend_micros")
    return out


def _scopes(scopes: object) -> list[str]:
    if isinstance(scopes, (str, bytes)) or not isinstance(scopes, Sequence):
        raise ValueError("scopes is a list of search and read")
    out = list(scopes)
    if not out or not all(isinstance(s, str) and s in _SCOPES for s in out) or len(set(out)) != len(out):
        raise ValueError("scopes is one or both of search and read, each once")
    return out


def mint_body(
    *,
    as_of: object,
    expires_at: object,
    budget: object,
    scopes: object = None,
    group_id: object = None,
    label: object = None,
) -> dict[str, object]:
    """The `POST /v1/run-keys` body: exactly the fields given, times as UTC `Z` whole seconds. A ValueError names
    the field and never its value. The service re-checks everything, and alone applies the future, 30-day and
    minting-key-expiry rules on `expires_at`."""
    body: dict[str, object] = {
        "as_of": fmt_z(parse_cutoff(as_of, "as_of")),
        "expires_at": _expiry(expires_at),
        "budget": _budget(budget),
    }
    if scopes is not None:
        body["scopes"] = _scopes(scopes)
    if group_id is not None:
        if not isinstance(group_id, str) or not TAG_RE.fullmatch(group_id):
            raise ValueError("group_id must be 1-128 of [A-Za-z0-9._:-]")
        body["group_id"] = group_id
    if label is not None:
        if not isinstance(label, str):
            raise ValueError("label must be a string")
        body["label"] = label
    return body


def take_secret(body: dict[str, object]) -> object:
    """Pops `key` out of a 201's parsed body, before anything else reads it."""
    return body.pop("key", None)


def echoes_key(body: object, key: str) -> bool:
    """True if any string in `body` (a parsed JSON value: every key and value, nested at any depth) contains
    `key`, in any case. Iterative, so a deep body cannot exhaust the stack."""
    needle = key.lower()
    stack: builtins.list[object] = [body]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if needle in item.lower():
                return True
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)  # keeps every index
REDACTED = "<redacted>"  # no `sr` prefix: a replacement never starts a key
_SCRUB_PASSES = 64


def _replace_all(text: str, lowered: str, needle: str) -> str:
    """`text` with every occurrence of `needle` in `lowered` (`text`, ASCII-lowered) replaced by `<redacted>`."""
    parts: builtins.list[str] = []
    end = 0
    start = lowered.find(needle)
    while start >= 0:
        parts.append(text[end:start])
        end = start + len(needle)
        start = lowered.find(needle, end)
    parts.append(text[end:])
    return REDACTED.join(parts)


def _spelled_by_token(needle: str) -> bool:
    """True if a run of `<redacted>` tokens holds `needle`: replacing it would only make another."""
    return needle in REDACTED * (len(needle) // len(REDACTED) + 2)


def _scrub_text(text: str, needles: Sequence[str]) -> str:
    """`text` with each needle (ASCII-lowered, non-empty), in any ASCII case, replaced by `<redacted>`, pass after
    pass until a pass finds none. A replacement can join the text around it into a needle (with a needle `K`
    replaced, `sr-K` reads `sr-<redacted>`, which may be another needle), and the next pass takes that too,
    so the result holds no needle. Each pass that changes something turns at least one character of the original
    text into a token, so the passes end; a needle that the tokens themselves spell would not, so a string that
    shows one becomes empty, as does one still changing after 64 passes."""
    for _ in range(_SCRUB_PASSES):
        changed = False
        for needle in needles:
            lowered = text.translate(_ASCII_LOWER)
            if needle not in lowered:
                continue
            if _spelled_by_token(needle):
                return ""
            text = _replace_all(text, lowered, needle)
            changed = True
        if not changed:
            return text
    return ""


def scrub_keys(value: object, keys: Iterable[str]) -> object:
    """`value` (a parsed JSON value) with each of `keys`, in any ASCII case, replaced by `<redacted>` in every string
    at any depth, object keys too, until no string holds any of them (`_scrub_text`). Containers are changed in
    place (iteratively: a deep value cannot exhaust the stack); a bare string is returned scrubbed. Empty keys are
    ignored."""
    needles = builtins.list(dict.fromkeys(key.translate(_ASCII_LOWER) for key in keys if key))
    if not needles:
        return value
    if isinstance(value, str):
        return _scrub_text(value, needles)
    stack: builtins.list[object] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for name in builtins.list(item):
                inner = item.pop(name)
                if isinstance(inner, str):
                    inner = _scrub_text(inner, needles)
                elif isinstance(inner, (dict, list)):
                    stack.append(inner)
                item[_scrub_text(name, needles) if isinstance(name, str) else name] = inner
        elif isinstance(item, list):
            for i, inner in enumerate(item):
                if isinstance(inner, str):
                    item[i] = _scrub_text(inner, needles)
                elif isinstance(inner, (dict, list)):
                    stack.append(inner)
    return value


# a minted key: `sr-` and at least 16 more printable ASCII characters but space (the service's are `sr-` and 32
# random bytes, encoded), at most 4096 in all
_MINTED_KEY = re.compile(r"sr-[!-~]{16,4093}")


def minted_key_usable(value: object) -> TypeGuard[str]:
    """True if a 201's `key` is a string of the minted shape: `sr-` followed by 16 to 4093 printable ASCII
    characters but space. A bare or short prefix is no key."""
    return isinstance(value, str) and _MINTED_KEY.fullmatch(value) is not None


class _Malformed(Exception):
    """An optional field that is present (and not null) but ill-typed: the caller names it."""


def _count(v: object) -> int | None:
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise _Malformed
    return v


def _key_budget(v: object) -> KeyBudget:
    if v is None:
        return KeyBudget()
    if not isinstance(v, dict):
        raise _Malformed
    return KeyBudget(_count(v.get("searches")), _count(v.get("reads")), _count(v.get("spend_micros")))


def _str_or_none(v: object) -> str | None:
    if v is None or isinstance(v, str):
        return v
    raise _Malformed


def _scope_tuple(v: object) -> tuple[str, ...]:
    if v is None:
        return ()
    if not isinstance(v, list) or not all(isinstance(s, str) for s in v):
        raise _Malformed
    return tuple(v)


def _instant_or_none(v: object) -> dt.datetime | None:
    if v is None:
        return None
    parsed = parse_instant(v)
    if parsed is None:
        raise _Malformed
    return parsed


def parse_run_key(wire: object, *, status: int, request_id: str | None) -> RunKeyInfo:
    """One run key from a 201 or a listing entry. `id`, `as_of` (whole seconds), `expires_at` and `active` are
    required: missing or ill-typed, an UnexpectedResponse naming the field. The other fields may be absent or null
    (None, an empty KeyBudget, no scopes); present with another type, they are an UnexpectedResponse too (never
    coerced). Never reads a `key` field."""

    def bad(field: str) -> UnexpectedResponse:
        return UnexpectedResponse(f"a run key has no readable {field}", status=status, request_id=request_id)

    if not isinstance(wire, dict):
        raise UnexpectedResponse("a run key is not an object", status=status, request_id=request_id)
    run_key_id = valid_run_key_id(wire.get("id"))
    if run_key_id is None:
        raise bad("id")
    as_of = parse_echo(wire.get("as_of"))
    if as_of is None:
        raise bad("as_of")
    expires_at = parse_instant(wire.get("expires_at"))
    if expires_at is None:
        raise bad("expires_at")
    active = wire.get("active")
    if not isinstance(active, bool):
        raise bad("active")
    fields: Mapping[str, object] = wire

    def optional(name: str, read: Callable[[object], _T]) -> _T:
        try:
            return read(fields.get(name))
        except _Malformed:
            pass
        raise bad(name)

    return RunKeyInfo(
        id=run_key_id,
        as_of=as_of,
        budget=optional("budget", _key_budget),
        used=optional("used", _key_budget),
        scopes=optional("scopes", _scope_tuple),
        group_id=optional("group_id", _str_or_none),
        label=optional("label", _str_or_none),
        parent_key_id=optional("parent_key_id", _str_or_none),
        created_at=optional("created_at", _instant_or_none),
        expires_at=expires_at,
        active=active,
    )


def _pop_listed_keys(entries: object) -> builtins.list[str]:
    """Pops the `key` field of every entry of a listing's `run_keys` (when it is a list) and returns the string
    values: credentials the listing must not show anywhere."""
    listed: builtins.list[str] = []
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict):
                value = entry.pop("key", None)
                if isinstance(value, str) and value:
                    listed.append(value)
    return listed


def parse_listing(
    body: Mapping[str, object],
    *,
    request_id: str | None,
    scrub: Callable[[object, Sequence[str]], object] = scrub_keys,
) -> builtins.list[RunKeyInfo]:
    """`GET /v1/run-keys`: the run keys in the service's order (newest first). Before anything is read or can raise,
    every entry's `key` field is popped, and `scrub` (`scrub_keys`; the client's adds its own key) replaces those
    values by `<redacted>`, in any ASCII case, in every string of the body and in the request id, together and
    until none is left. A request id that held one is dropped, so no error built here carries a credential."""
    entries = body.get("run_keys")
    listed = _pop_listed_keys(entries)
    held: builtins.list[object] = [body, request_id]
    scrub(held, listed)
    del listed
    request_id = request_id if held[1] == request_id else None
    del held
    if not isinstance(entries, list):
        raise UnexpectedResponse("run_keys is not a list", status=200, request_id=request_id)
    return [parse_run_key(entry, status=200, request_id=request_id) for entry in entries]


def parse_revocation(body: Mapping[str, object], run_key_id: str, *, request_id: str | None) -> str:
    """The id, when the answer is `{"id": <that id>, "revoked": true}`; anything else is an UnexpectedResponse."""
    if body.get("id") != run_key_id or body.get("revoked") is not True:
        raise UnexpectedResponse("the revocation was not confirmed", status=200, request_id=request_id)
    return run_key_id


def mint_mismatch(info: RunKeyInfo, sent: Mapping[str, object], wire: Mapping[str, object]) -> str | None:
    """The first field of the mint body `sent` that the 201 (`info`, read from `wire`) does not echo, by name; None
    if all match. `as_of` and `expires_at` are the same instant in whole seconds (both were sent as UTC whole
    seconds; the echo may use another offset or a zero fraction, never a non-zero one, which `parse_echo` refuses
    before any truncation); each budget field sent is equal; `scopes`, if sent, is the same set; `group_id`, if
    sent, is equal. `label` is not compared."""
    if info.as_of != parse_instant(sent["as_of"]):
        return "as_of"
    if parse_echo(wire.get("expires_at")) != parse_instant(sent["expires_at"]):
        return "expires_at"
    budget = sent["budget"]
    if isinstance(budget, Mapping):
        for name in _BUDGET_FIELDS:
            if name in budget and getattr(info.budget, name) != budget[name]:
                return f"budget.{name}"
    scopes = sent.get("scopes")
    if isinstance(scopes, list) and set(info.scopes) != set(scopes):
        return "scopes"
    if "group_id" in sent and info.group_id != sent["group_id"]:
        return "group_id"
    return None


def mint_failure(exc: JevlinError) -> JevlinError | None:
    """What a failed mint raises instead of `exc` (None: `exc` itself). The class keeps the client's mapping;
    the fixed text says what the failure means for a mint:

    - `502 reload_failed` and `503 paused`: no key was minted;
    - `run_key_not_revoked`: `RunKeyNotRevoked`, its `.message` kept (redacted);
    - any other 5xx, or no response: a key may have been minted;
    - a 201 that could not be read: a key was minted without a readable id;
    - another 2xx (200, 202, ...), or a 5xx whose body was too large or not read: a key may have been minted;
    - every 4xx (and every other error): unchanged.
    """
    if isinstance(exc, ServerError):
        if exc.code == "run_key_not_revoked":
            return RunKeyNotRevoked(message=exc.message, status=exc.status, code=exc.code, request_id=exc.request_id)
        text = NOT_MINTED_TEXT if (exc.code, exc.status) in _NOT_MINTED else MAYBE_MINTED_TEXT
        return ServerError(text, status=exc.status, code=exc.code, request_id=exc.request_id)
    if isinstance(exc, TransportError):
        return TransportError(exc.reason, note=MAYBE_MINTED_TEXT)
    if isinstance(exc, UnexpectedResponse) and exc.status == 201:
        return UnexpectedResponse(NO_ID_TEXT, status=201, request_id=exc.request_id)
    if isinstance(exc, UnexpectedResponse) and exc.status is not None and (200 <= exc.status < 300 or exc.status >= 500):
        # another 2xx, or a 5xx whose body was too large or not read (its code unknown): the service may have
        # minted a key
        return UnexpectedResponse(MAYBE_MINTED_TEXT, status=exc.status, request_id=exc.request_id)
    return None


# ---------------------------------------------------------------------------------------------- the secret file


def _open_directory(path: str) -> int | str:
    """The directory part of `path` exactly as given (`.` when there is none), opened read-only: its descriptor, or
    why not as a fixed text. It is never collapsed (`abspath`, `normpath`), so a `..` after a link is resolved by
    the OS, as it is for the file. Never raises."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        return os.open(os.path.dirname(path) or ".", flags)
    except (FileNotFoundError, NotADirectoryError):
        return "the secret file's directory does not exist (it is not created)"
    except (OSError, ValueError):
        return "cannot open the secret file's directory (nothing was sent)"


def _directory_problem(dfd: int) -> str | None:
    """Why the directory open on `dfd` is refused, or None. It must be owned by the effective uid and not writable
    by group or other, so nobody else can unlink, rename or replace the secret file in it. Never raises."""
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:
        return None
    try:
        st = os.fstat(dfd)
    except OSError:
        return "cannot read the secret file's directory (nothing was sent)"
    if st.st_uid != geteuid() or stat.S_IMODE(st.st_mode) & 0o022:
        return "the secret file's directory must be owned by you and not writable by group or other"
    return None


def _open_exclusive(name: str, dfd: int | None) -> int | str:
    """A new file `name` (in the directory open on `dfd`, if given), created empty with mode 0600, opened for
    writing: its descriptor, or why not as a fixed text. Never raises, so no OSError (which names the path)
    reaches the caller's error."""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    try:
        return os.open(name, flags, 0o600, dir_fd=dfd)
    except FileExistsError:
        return "the secret file already exists (or is a link or a directory): mint to a new path"
    except (FileNotFoundError, NotADirectoryError):
        return "the secret file's directory does not exist (it is not created)"
    except (OSError, ValueError):
        return "cannot create the secret file"


def _check_created(fd: int) -> tuple[str | None, tuple[int, int] | None]:
    """(why the new file is refused or None, its (inode, device) or None if unreadable). On POSIX it must be a
    regular file with no group or other permission bits. Never raises."""
    try:
        st = os.fstat(fd)
    except OSError:
        return "cannot read the secret file it created", None
    ident = (st.st_ino, st.st_dev)
    if _HAS_NOFOLLOW and (not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) & 0o077):
        return "the secret file was not created as a private regular file", ident
    return None, ident


def _sync_directory(dfd: int) -> bool:
    """fsyncs the directory open on `dfd`, the one the new file was created in, so the file's entry survives a crash
    before a key is minted into it. True on success. Never raises."""
    try:
        os.fsync(dfd)
    except OSError:
        return False
    return True


# what filling the secret file came to
_WRITTEN = "written"
_WRITE_FAILED = "failed"  # the path still names our file: it is removed
_PATH_MOVED = "moved"  # the path no longer names our file: it is left alone
_FILE_OK = "ok"


def _file_state(fd: int, path: str) -> str:
    """`_FILE_OK` if `path` still names the file open on `fd` (a regular file, not a link, on the same device and
    inode) and, on POSIX, that file is owned by the effective uid with no group or other bits. `_PATH_MOVED` if
    the path names something else (or nothing); `_WRITE_FAILED` if the file is ours but no longer private.
    Never raises."""
    try:
        opened = os.fstat(fd)
        named = os.lstat(path)
    except (OSError, ValueError):
        return _PATH_MOVED
    if not stat.S_ISREG(named.st_mode) or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino):
        return _PATH_MOVED
    geteuid = getattr(os, "geteuid", None)
    if _HAS_NOFOLLOW and geteuid is not None and (opened.st_uid != geteuid() or stat.S_IMODE(opened.st_mode) & 0o077):
        return _WRITE_FAILED
    return _FILE_OK


def _wipe(fd: int) -> None:
    """Truncates the file open on `fd` to nothing and fsyncs it, best effort: the key written to an inode the path
    no longer names (moved or unlinked) does not stay on disk."""
    try:
        os.ftruncate(fd, 0)
        os.fsync(fd)
    except OSError:
        pass


def _write_line(fd: int, secret: Secret, path: str) -> str:
    """Writes the key and a newline to `fd`, fsyncs and closes it. Before the write and after the fsync, `path`
    must still name that file and the file must still be private (`_file_state`); if not, nothing is written
    (before), or the written file is wiped (after), and the result is that state. Never raises: an OSError, and
    this frame (the only one that holds the key's bytes), end here."""
    try:
        try:
            state = _file_state(fd, path)
            if state != _FILE_OK:
                return state
            view = memoryview((secret.reveal() + "\n").encode("ascii"))
            while view:
                n = os.write(fd, view)
                if n <= 0:
                    return _WRITE_FAILED
                view = view[n:]
            os.fsync(fd)
            state = _file_state(fd, path)
            if state != _FILE_OK:
                _wipe(fd)
                return state
        finally:
            os.close(fd)
    except OSError:
        return _WRITE_FAILED
    return _WRITTEN


class _SecretFile:
    """The `secret_file`: created empty (0600, exclusive, a link refused) and its directory fsynced before the
    mint is sent, filled and fsynced on a 201, removed after any other answer."""

    __slots__ = ("_path", "_fd", "_ident")

    def __init__(self, path: str, fd: int, ident: tuple[int, int]) -> None:
        self._path = path
        self._fd: int | None = fd
        self._ident = ident

    @classmethod
    def create(cls, secret_file: str | os.PathLike[str]) -> "_SecretFile":
        """ConfigError, with a fixed text that never names the path, when the path exists, is a link or a
        directory, or its directory is missing. ValueError (POSIX) when the directory is not owned by the
        effective uid or is writable by group or other. Nothing is created then.

        On POSIX the directory is the path's directory part as given, opened once: that descriptor is checked
        (`fstat`), the file is created in it by name (`dir_fd`), and it is fsynced, so all three are the directory
        the OS resolves, never a lexically collapsed one."""
        try:
            fspath: object = os.fspath(secret_file)
        except TypeError:
            fspath = None
        if not isinstance(fspath, str) or not fspath:
            raise ConfigError("secret_file must be a str or an os.PathLike")
        path = os.path.expanduser(fspath)
        if not os.path.basename(path):
            raise ConfigError("the secret file must name a file, not a directory")
        if not _BY_DIR_FD:
            return cls._create_in(path, None)
        dfd = _open_directory(path)
        if isinstance(dfd, str):
            raise ConfigError(dfd)
        try:
            return cls._create_in(path, dfd)
        finally:
            try:
                os.close(dfd)
            except OSError:
                pass

    @classmethod
    def _create_in(cls, path: str, dfd: int | None) -> "_SecretFile":
        """`create`'s work, given the directory's descriptor (None: no directory checks, as on Windows)."""
        if dfd is not None:
            problem = _directory_problem(dfd)
            if problem is not None:
                raise ValueError(problem)
        opened = _open_exclusive(os.path.basename(path) if dfd is not None else path, dfd)
        if isinstance(opened, str):
            raise ConfigError(opened)
        problem, ident = _check_created(opened)
        if problem is not None or ident is None:
            created = cls(path, opened, ident if ident is not None else (-1, -1))
            if ident is None:
                created.close()  # its identity is unknown: leave the path alone
            else:
                created.discard()
            raise ConfigError(problem or "cannot read the secret file it created")
        created = cls(path, opened, ident)
        if dfd is not None and not _sync_directory(dfd):
            created.discard()
            raise ConfigError("cannot sync the secret file's directory (nothing was sent)")
        return created

    def fill(self, secret: Secret) -> str:
        """Writes the key and a newline, fsyncs, closes: `_WRITTEN`, `_WRITE_FAILED`, or `_PATH_MOVED` when the
        path no longer names the file this mint created (checked before the write and after the fsync)."""
        fd, self._fd = self._fd, None
        return _write_line(fd, secret, self._path) if fd is not None else _WRITE_FAILED

    def close(self) -> None:
        """Closes the descriptor if still open, and leaves the file (an interrupted mint's empty file stays)."""
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def discard(self) -> None:
        """Closes and removes the file, if the path still names the file this mint created."""
        self.close()
        _unlink_if(self._path, self._ident)


def _unlink_if(path: str, ident: tuple[int, int] | None) -> None:
    try:
        st = os.lstat(path)
        if ident is None or (st.st_ino, st.st_dev) == ident:
            os.unlink(path)
    except OSError:
        pass


# ---------------------------------------------------------------------------------------------- the routes


class _Revocation:
    """One mint's revocation. `run_key_id` is set only once the 201's id has passed the shape check and the
    credential scan: no `DELETE` carries any other id. `attempted` allows one `DELETE` per mint; `outcome` is
    its result (None while unknown: not sent, or the attempt raised)."""

    __slots__ = ("run_key_id", "attempted", "outcome")

    def __init__(self) -> None:
        self.run_key_id: str | None = None
        self.attempted = False
        self.outcome: bool | None = None


class RunKeys:
    """`client.run_keys`: mint, list and revoke pinned run keys. The client's key must hold `keys:mint`; a run
    key itself is refused these routes (`403 pinned_key_dated_only`). The routes are live on the hosted
    service; a deployment without run keys answers `404 unknown_route` (a `RequestRefused`)."""

    __slots__ = ("_client",)

    def __init__(self, client: "Client") -> None:
        self._client = client

    def __repr__(self) -> str:
        return f"RunKeys({self._client!r})"

    def mint(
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
        """Mints a pinned run key (`POST /v1/run-keys`). Exactly one of `secret_file` and `return_secret=True`
        says where the one-time secret goes; neither or both is a ValueError, before anything is sent.

        - `secret_file`: before sending, the file is created empty with mode 0600 (`O_CREAT|O_EXCL`, and
          `O_NOFOLLOW` where the platform has it). A path that exists, is a link or a directory, or whose directory
          is missing is a ConfigError with nothing sent. The file's directory is fsynced before sending (on POSIX;
          if that fails, the file is removed and a ConfigError raised, nothing sent). On the 201 the key and a
          newline are written and fsynced;
          read it back with `KeySource.from_file`. After any other answer the file is removed. If the write fails,
          the key is revoked with one `DELETE`, the file removed, and `RunKeyWriteError` raised. If the path no
          longer names the file created (removed or replaced while the mint was in flight, checked before the write
          and after the fsync), the key is revoked the same way and the path is left alone. On Windows (no
          `O_NOFOLLOW`) the file is created without the link refusal and without the mode check: keep it in a
          directory only you can read. On POSIX the directory must be owned by you and not writable by group or
          other (else a ValueError, nothing sent), and the file must stay yours and private until the key is
          written (else the key is revoked). The directory must be private to the trainer: a process that can
          change it can still unlink the file as it is closed, which no check can see (a documented limit).
          If the process dies while the mint is in flight, the empty file stays and
          a new mint refuses that path until you remove it (check `list()`: a key may have been minted).
        - `return_secret=True`: `MintResult.secret` is a `Secret` (redacted `repr`, `str` and `format`; cannot be
          pickled). Keeping it out of argv, logs and files is yours.

        The 201 must describe the key asked for: the same `as_of` and `expires_at`, each budget field given, the
        same set of `scopes` and the same `group_id` if given. Otherwise nothing is written or returned, the key is
        revoked with one `DELETE`, and `RunKeyMismatch` names the field. Pin the worker's client to the `as_of`
        you passed here, not to `info.as_of`.

        `as_of` is the key's cutoff (an aware datetime or RFC 3339 with a zone, whole seconds); `expires_at` is sent
        as UTC whole seconds (a fraction is cut). `budget` sets at least one of `searches`, `reads` and
        `spend_micros`, each a non-negative int. `scopes` is one or both of "search" and "read"; `group_id` is 1-128
        of [A-Za-z0-9._:-]; `label` any string.

        Retries: only a 429 (`rate_limited`: nothing was minted) is retried, under the client's `RetryPolicy`. A
        `502 reload_failed` or `503 paused` raises `ServerError` saying no key was minted; `500
        run_key_not_revoked` raises `RunKeyNotRevoked` (the key's id is in `.message`); any other 5xx (also one
        whose body was too large to read), a 2xx other than 201, or no response raises at once saying a key may
        have been minted: check `list()`.
        """
        if not isinstance(return_secret, bool):
            raise ValueError("return_secret must be a bool")
        if (secret_file is None) != return_secret:
            raise ValueError("pass exactly one of secret_file and return_secret=True: the secret is shown once")
        body = mint_body(
            as_of=as_of, expires_at=expires_at, budget=budget, scopes=scopes, group_id=group_id, label=label
        )
        target = _SecretFile.create(secret_file) if secret_file is not None else None
        # the 201 travels in a list that _deliver empties, so no frame of this method keeps it (its headers may
        # echo the key) while the secret is handled
        replies: builtins.list["Reply"] = []
        try:
            replacement: JevlinError | None = None
            try:
                reply = self._client._send(
                    "POST",
                    RUN_KEYS_PATH,
                    body,
                    retry_statuses=MINT_RETRY_STATUSES,
                    success=201,
                    keep_message=_MINT_KEEPS,
                )
                replies.append(reply)
                del reply
            except JevlinError as exc:
                # an answer (or no response): the file goes. Any other exception (an interrupt) leaves it empty.
                if target is not None:
                    target.discard()
                replacement = mint_failure(exc)
                if replacement is None:
                    raise
            if replacement is not None:
                # raised outside the except block: the original error, whose frames hold the raw answer, is dropped
                raise replacement
            return self._deliver(replies, target, body)
        finally:
            if target is not None:
                target.close()

    def _deliver(
        self, replies: builtins.list["Reply"], target: _SecretFile | None, sent: Mapping[str, object]
    ) -> MintResult:
        """A 201: the secret to the file or to a Secret. The key is popped first, and the local that holds it is
        dropped before anything can raise. The 201 must describe the key that was asked for (`sent`): on any
        mismatch nothing is written, the key is revoked with one `DELETE`, and `RunKeyMismatch` is raised.

        Either credential (the minted key, or this client's own key in any case) anywhere else in the 201 (the
        request id from the body or a header, a label, any string at any depth, or the `key` field itself for the
        client's key) is a bad 201: one `DELETE`, the file removed, `RunKeyWriteError`, with the request id dropped
        and the body cleared first. An id that holds either counts as no readable id (no `DELETE`: the credential
        would travel in a URL)."""
        revocation = _Revocation()
        try:
            return self._receive(replies, target, sent, revocation)
        except (RunKeyWriteError, RunKeyMismatch, UnexpectedResponse):
            raise  # each of these already revoked the key (when its id was checked) and removed the file
        except BaseException as exc:
            # anything else (an interrupt) from the first look at the 201 on: the key may be live
            self._clean_up_interrupted(exc, revocation, target)
            raise

    def _receive(
        self,
        replies: builtins.list["Reply"],
        target: _SecretFile | None,
        sent: Mapping[str, object],
        revocation: _Revocation,
    ) -> MintResult:
        """`_deliver`'s work, in a frame of its own: the frames that hold the key are all below `_deliver`, so an
        interrupt's cleanup can clear them."""
        reply = replies.pop()
        body, request_id, echoed = reply.body, reply.request_id, reply.own_key_echoed
        del reply  # the reply (and its headers) is freed here
        raw = take_secret(body)
        secret = Secret(raw) if minted_key_usable(raw) else None
        run_key_id = valid_run_key_id(body.get("id"))
        # both credentials, in any case: the minted key, and this client's own key (checked by the client, so no
        # frame here holds it). A minted key that is the client's own key is no usable key.
        minted = raw if isinstance(raw, str) and raw else None

        def holds_either(value: object) -> bool:
            return self._client._holds_own_key(value) or (minted is not None and echoes_key(value, minted))

        if self._client._holds_own_key(raw):
            secret = None
        if request_id is not None and holds_either(request_id):  # from the body or the X-Request-Id header
            request_id = None
            echoed = True
        if run_key_id is not None and holds_either(run_key_id):
            run_key_id = None  # no DELETE: a credential would travel in its URL
        revocation.run_key_id = run_key_id  # shape-checked and scanned: from here on, an interrupt revokes it
        if holds_either(body):
            echoed = True
        del raw, minted, holds_either
        if echoed:
            body.clear()
        if run_key_id is None:
            del secret
            if target is not None:
                target.discard()
            raise UnexpectedResponse(NO_ID_TEXT, status=201, request_id=request_id)
        return self._settle(run_key_id, body, request_id, secret, echoed, target, sent, revocation)

    def _settle(
        self,
        run_key_id: str,
        body: dict[str, object],
        request_id: str | None,
        secret: Secret | None,
        echoed: bool,
        target: _SecretFile | None,
        sent: Mapping[str, object],
        revocation: _Revocation,
    ) -> MintResult:
        """The rest of a 201 whose id is readable: the secret delivered, or the key revoked and an error raised."""
        if secret is None or echoed:
            del secret
            revoked = self._revoke(revocation) is True
            if target is not None:
                target.discard()
            raise RunKeyWriteError(run_key_id, revoked)
        info: RunKeyInfo | None
        try:
            info = parse_run_key(body, status=201, request_id=request_id)
        except UnexpectedResponse:
            info = None
        if info is None:
            del secret
            revoked = self._revoke(revocation) is True
            if target is not None:
                target.discard()
            text = _MALFORMED_REVOKED_TEXT if revoked else _MALFORMED_KEPT_TEXT
            raise UnexpectedResponse(text, status=201, request_id=request_id)
        mismatch = mint_mismatch(info, sent, body)
        if mismatch is not None:
            del secret
            revoked = self._revoke(revocation) is True
            if target is not None:
                target.discard()
            raise RunKeyMismatch(run_key_id, revoked, mismatch)
        if target is None:
            return MintResult(info, secret)
        outcome = target.fill(secret)
        del secret
        if outcome != _WRITTEN:
            revoked = self._revoke(revocation) is True
            if outcome == _WRITE_FAILED:
                target.discard()  # a path that no longer names our file is left alone
            raise RunKeyWriteError(run_key_id, revoked)
        return MintResult(info, None)

    def _clean_up_interrupted(self, exc: BaseException, revocation: _Revocation, target: _SecretFile | None) -> None:
        """After `exc` interrupted the delivery of a 201: one best-effort `DELETE` if the id has been checked (none
        otherwise: the key may be live), the file this mint created removed, and the frames below delivery (which
        may hold the key's bytes) cleared. The outcome goes on `exc` as `jevlin_run_key_revoked` (True: confirmed;
        False: not confirmed, or no `DELETE` could be sent; None: the `DELETE` itself failed with an error other
        than a JevlinError). When `exc` has no context, an error saying what became of the key is its context: a
        `RunKeyWriteError` for a checked id (its text is that id, which holds neither credential, and a bool), or
        an `UnexpectedResponse` saying the key may be live.

        The mint's one `DELETE` is not sent twice (if delivery already tried it, its outcome stands), and `exc` is
        what propagates: the revocation and the file's removal each catch anything they raise (a second interrupt
        too), and the first such failure's type name goes on `exc` as `jevlin_cleanup_error`."""
        run_key_id = revocation.run_key_id
        failed: str | None = None
        revoked: bool | None
        try:
            revoked = self._revoke(revocation)
        except BaseException as second:  # noqa: BLE001 - recorded on exc, which is what propagates
            revoked = revocation.outcome
            failed = type(second).__name__
        if target is not None:
            try:
                target.discard()
            except BaseException as second:  # noqa: BLE001 - recorded on exc, which is what propagates
                failed = failed or type(second).__name__
        traceback.clear_frames(exc.__traceback__)
        try:
            setattr(exc, "jevlin_run_key_revoked", revoked)
            if failed is not None:
                setattr(exc, "jevlin_cleanup_error", failed)
        except (AttributeError, TypeError):
            pass
        if exc.__context__ is None:
            if run_key_id is not None:
                exc.__context__ = RunKeyWriteError(run_key_id, revoked is True)
            else:
                exc.__context__ = UnexpectedResponse(_UNCHECKED_TEXT, status=201)

    def _revoke(self, revocation: _Revocation) -> bool | None:
        """The mint's one revocation attempt: a `DELETE` for the checked id, no retry. True only when the service
        confirms it; False when it does not, or no checked id is known (nothing is sent). A later call sends
        nothing and returns the attempt's outcome (None if that attempt raised, so its outcome is unknown)."""
        run_key_id = revocation.run_key_id
        if run_key_id is None:
            return False
        if revocation.attempted:
            return revocation.outcome
        revocation.attempted = True
        try:
            reply = self._client._send("DELETE", run_key_path(run_key_id), None, retry_statuses=frozenset())
            parse_revocation(reply.body, run_key_id, request_id=reply.request_id)
        except JevlinError:
            revocation.outcome = False
            return False
        revocation.outcome = True
        return True

    def list(self) -> builtins.list[RunKeyInfo]:
        """`GET /v1/run-keys`: the project's run keys, newest first, as the service sends them. No entry holds a
        secret: a `key` field, if one were sent, is dropped and its value, and this client's key, are replaced by
        `<redacted>` (any case) wherever else they appear, the request id included (dropped if it held one).
        Retried like any call."""
        reply = self._client._send("GET", RUN_KEYS_PATH, None)
        try:
            return parse_listing(reply.body, request_id=reply.request_id, scrub=self._client._scrub_with_own_key)
        except BaseException:
            del reply  # its headers and request id may echo a listed key: no frame of the error keeps them
            raise

    def revoke(self, run_key_id: str) -> str:
        """`DELETE /v1/run-keys/{id}`: the id, once the service answers `revoked: true`. A malformed id is a
        ValueError before anything is sent; an unknown one is `404 run_key_not_found`. Retried like any call
        (revoking twice is safe)."""
        checked = valid_run_key_id(run_key_id)
        if checked is None:
            raise ValueError("a run key id is 1 to 128 of [A-Za-z0-9._:-]")
        reply = self._client._send("DELETE", run_key_path(checked), None)
        return parse_revocation(reply.body, checked, request_id=reply.request_id)
