"""Keys: held only in memory, in a Secret. Read from a mode-0600 file or an environment variable.

A key is printable ASCII with no spaces (`[\\x21-\\x7e]`), 1 to 4096 characters. No error here ever echoes a key,
a file path or a variable name, and no frame that raises one holds the value it refused.
"""
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NoReturn, SupportsIndex

from .errors import ConfigError

_IS_WINDOWS = os.name == "nt"
_MAX_KEY_BYTES = 4096
_KEY_RE = re.compile(r"[\x21-\x7e]{1,4096}")
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


def _key_problem(value: object) -> str | None:
    """The rule a key breaks, as fixed text, or None if it is a usable key. Never the value."""
    if not isinstance(value, str):
        return "a key must be a string"
    if not value:
        return "the key is empty"
    if len(value) > _MAX_KEY_BYTES:
        return "the key is longer than 4096 characters"
    if any(ch.isspace() for ch in value):
        return "the key must be one line with no spaces inside"
    if not _KEY_RE.fullmatch(value):
        return "the key must be printable ASCII (no byte-order mark, typographic quote or accented letter)"
    return None


class Secret:
    """A key. repr and str are redacted, it cannot be pickled or copied, and `reveal()` is the one way to the
    string (called only where the Authorization header of one request is built)."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        problem = _key_problem(value)
        if problem is not None:
            del value  # the frame that raises holds no refused key
            raise ConfigError(problem)
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret(<redacted>)"

    def __str__(self) -> str:
        return "Secret(<redacted>)"

    def __reduce__(self) -> NoReturn:
        raise TypeError("a Secret cannot be pickled or copied")

    def __reduce_ex__(self, protocol: SupportsIndex) -> NoReturn:
        raise TypeError("a Secret cannot be pickled or copied")

    def __copy__(self) -> NoReturn:
        raise TypeError("a Secret cannot be pickled or copied")

    def __deepcopy__(self, memo: dict[int, Any]) -> NoReturn:
        raise TypeError("a Secret cannot be pickled or copied")

    def __getstate__(self) -> NoReturn:
        raise TypeError("a Secret cannot be pickled or copied")


@dataclass(frozen=True)
class _Refused:
    """Why a key source was refused: fixed text, never a value, a path or a name."""

    reason: str


def _key_or_refusal(text: str) -> str | _Refused:
    key = text.strip()
    problem = _key_problem(key)
    return key if problem is None else _Refused(problem)


def _decode(raw: bytes) -> str | None:
    try:
        return raw.decode("utf-8-sig")  # one leading byte-order mark is dropped
    except UnicodeDecodeError:
        return None


def _read_key_file(path: str | os.PathLike[str]) -> str | _Refused:
    """The key in the file at `path`, or why not. Never raises: an OSError's file name and a decode error's
    bytes stay in this frame, which has returned before the caller raises."""
    try:
        p = os.path.expanduser(os.fspath(path))
    except TypeError:
        return _Refused("the key file path must be a str or an os.PathLike")
    if not isinstance(p, str):
        return _Refused("the key file path must be a str or an os.PathLike")
    try:
        before = os.lstat(p)
    except (OSError, ValueError):
        return _Refused("there is no key file at the given path")
    if stat.S_ISLNK(before.st_mode):
        return _Refused("the key file is a symlink; use the real file")
    if not stat.S_ISREG(before.st_mode):
        return _Refused("the key file is not a regular file")
    # O_BINARY (Windows): without it the file is read in text mode, where CRLF becomes LF and a Ctrl-Z byte ends
    # the file, so neither the size cap nor the bytes checked would be the file's own
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(p, flags)
    except OSError:
        return _Refused("cannot open the key file")
    try:
        after = os.fstat(fd)
        if not stat.S_ISREG(after.st_mode) or (after.st_ino, after.st_dev) != (before.st_ino, before.st_dev):
            return _Refused("the key file changed while it was read")
        mode = stat.S_IMODE(after.st_mode)
        if not _IS_WINDOWS and mode & 0o077:
            return _Refused(f"the key file is readable by others (mode {mode:o}); run chmod 600 on it first")
        raw = os.read(fd, _MAX_KEY_BYTES + 3)
    except OSError:
        return _Refused("cannot read the key file")
    finally:
        os.close(fd)
    # the key (at most 4096 bytes) plus one line ending, as `run_keys.mint` writes it
    framed = raw[:-2] if raw.endswith(b"\r\n") else raw[:-1] if raw.endswith(b"\n") else raw
    if len(framed) > _MAX_KEY_BYTES:
        return _Refused("the key file is larger than 4096 bytes and one line ending")
    text = _decode(raw)
    if text is None:
        return _Refused("the key file is not UTF-8 text")
    return _key_or_refusal(text)


def _read_key_env(name: object, environ: Mapping[str, str] | None) -> str | _Refused:
    if not isinstance(name, str) or not _ENV_NAME_RE.fullmatch(name):
        return _Refused("the variable name must be letters, digits and underscores, not starting with a digit")
    raw = (os.environ if environ is None else environ).get(name)
    if raw is None:
        return _Refused("the environment variable is not set")
    return _key_or_refusal(raw)


class KeySource:
    """Where a key comes from. Both methods return a Secret, or raise ConfigError with a fixed text that never
    names the path, the variable or the value."""

    @staticmethod
    def from_file(path: str | os.PathLike[str]) -> Secret:
        """The file must exist, be a regular file (a symlink is refused), have no group or other permission bits
        (not checked on Windows: keep the file in a directory only you can read) and hold the key alone on one
        line: at most 4096 bytes, plus one trailing `\n` or `\r\n`. It is read as UTF-8; one leading byte-order
        mark is dropped."""
        found = _read_key_file(path)
        del path  # a key passed here by mistake stays out of the raising frame
        if isinstance(found, _Refused):
            raise ConfigError(found.reason)
        return Secret(found)

    @staticmethod
    def from_env(name: str = "JEVLIN_API_KEY", environ: Mapping[str, str] | None = None) -> Secret:
        """`name` must look like a variable name (letters, digits, underscores). The variable must be set and
        hold the key alone; surrounding whitespace is stripped."""
        found = _read_key_env(name, environ)
        del name, environ  # nor a name, nor a mapping that holds keys
        if isinstance(found, _Refused):
            raise ConfigError(found.reason)
        return Secret(found)
