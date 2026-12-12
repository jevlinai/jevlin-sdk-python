"""The refusal rules shared by check_dist.py (what ships) and check_hygiene.py (what is committed).

Standard library only. A rule reports a class label, never the text that matched.

Internal names are not matched here: they are checked before code is pushed, not in this repository. The classes
refused here are key shapes, email addresses, local paths, the test sentinel, URLs on hosts that are not allowed
(the project's own repository, its issue list, its files on `main` and its PyPI page excepted), and any `jevlinai/`
repository path other than this project's own.
"""
import re
import urllib.parse

ALLOWED_HOSTS = frozenset(
    {
        "api.jevlin.ai",
        "jevlin.ai",
        "docs.jevlin.ai",
        "platform.jevlin.ai",
        "example.com",
        "example.org",
        "www.apache.org",
        "json-schema.org",
        "img.shields.io",  # the README's badges; a badge's path may name this repository and no other (below)
    }
)
# the only URLs on another host that may ship: the project's own repository and its issue list, and the project's
# page on PyPI (with or without a trailing `/`)
ALLOWED_URLS = frozenset(
    {
        "https://github.com/jevlinai/jevlin-sdk-python",
        "https://github.com/jevlinai/jevlin-sdk-python/issues",
        "https://pypi.org/project/jevlin",
    }
)
# and a file or folder of the project's own repository on `main`, as the README links the guides (the README ships as
# the package's long description, so its links are absolute): after one of these prefixes, a path of plain segments
# (never `.` or `..`) and an optional `#anchor`, with no query and no percent-escape. Another branch or tag, another
# repository, another owner and another host are refused.
ALLOWED_URL_PREFIXES = (
    "https://github.com/jevlinai/jevlin-sdk-python/blob/main/",
    "https://github.com/jevlinai/jevlin-sdk-python/tree/main/",
)
_SEGMENT = r"(?!\.\.?(?![A-Za-z0-9._-]))[A-Za-z0-9._-]+"
_PREFIXED = (
    "(?:"
    + "|".join(re.escape(p) for p in ALLOWED_URL_PREFIXES)
    + rf")(?:{_SEGMENT}(?:/{_SEGMENT})*/?)?(?:#[A-Za-z0-9_-]+)?"
)
_PREFIXED_URL = re.compile(_PREFIXED)
# a badge URL as far as it names no `jevlinai/` repository but this one (a CI badge's path names the repository)
_OWN_BADGE = (
    r"https://img\.shields\.io/"
    r"(?:(?!(?i:jevlinai)/)[^\s'\"`<>()]|(?i:jevlinai)/jevlin-sdk-python(?![A-Za-z0-9._-]))*"
)
_ALLOWED_URL_TEXT = re.compile(
    "(?:"
    + "|".join(re.escape(u) for u in sorted(ALLOWED_URLS, key=len, reverse=True))
    + r")(?![A-Za-z0-9_/-])|"
    + _PREFIXED
    + r"(?![A-Za-z0-9_/-])|"
    + _OWN_BADGE
)

# an email address may ship only on one of these domains (empty: none; add a company domain here later)
ALLOWED_EMAIL_DOMAINS: frozenset[str] = frozenset()
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_NOREPLY = re.compile(r"(?:[A-Za-z0-9._%+-]+@users\.noreply\.github\.com|noreply@github\.com)", re.IGNORECASE)

SENTINEL_KEY = "sr-SENTINELKEY-0f3a9c51d2"  # the one test key; hygiene allows exactly this string

KEY_SHAPES: tuple[re.Pattern[str], ...] = (
    re.compile(r"sr-[A-Za-z0-9_-]{6,}"),
    re.compile(r"sk-[A-Za-z0-9]{10,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
LOCAL_PATHS: tuple[re.Pattern[str], ...] = (
    re.compile(r"/(?:Users|home)/", re.IGNORECASE),
    re.compile(r"[C]:\\+Users\\", re.IGNORECASE),
    re.compile(r"\.config[/]", re.IGNORECASE),
)
_URL_START = re.compile(r"https?://", re.IGNORECASE)
_URL_END = re.compile(r"""[\s'"`<>),]""")
_TRAILING_PUNCTUATION = ".;:!?]}"


def email_hit(text: str) -> bool:
    """True if `text` holds an email address on a domain that is not in ALLOWED_EMAIL_DOMAINS."""
    return any(m.group(1).lower() not in ALLOWED_EMAIL_DOMAINS for m in _EMAIL.finditer(text))


def key_shape_hit(text: str, allow_sentinel: bool = False) -> bool:
    if allow_sentinel:
        text = text.replace(SENTINEL_KEY, "")
    return any(p.search(text) for p in KEY_SHAPES)


def url_class(text: str) -> str | None:
    """The class of the first URL that may not ship, or None. Every scheme occurrence is parsed on its own."""
    for m in _URL_START.finditer(text):
        end = _URL_END.search(text, m.end())
        stop = end.start() if end is not None else len(text)
        candidate = text[m.start() : stop]
        if text[stop : stop + 1] == "@" or (text[stop : stop + 1] in (")", ",") and text[stop + 1 : stop + 2] == "@"):
            return "URL with userinfo"  # a host that ends at a stop character but is followed by userinfo
        try:
            parts = urllib.parse.urlsplit(candidate)
            if "@" in parts.netloc:
                return "URL with userinfo"
            trimmed = candidate.rstrip(_TRAILING_PUNCTUATION)
            if trimmed.rstrip("/") in ALLOWED_URLS or _PREFIXED_URL.fullmatch(trimmed):
                continue
            host = (urllib.parse.urlsplit(trimmed).hostname or "").rstrip(".")
        except ValueError:
            return "URL that does not parse"
        if not host and trimmed.lower() in ("http://", "https://"):
            continue  # a bare scheme, as in `startswith(("https://", "http://"))`
        if host not in ALLOWED_HOSTS:
            return "URL on a host that is not allowed"
    return None


def ship_class(text: str) -> str | None:
    """The class of the first thing in `text` that must not ship in a wheel or sdist, or None."""
    if key_shape_hit(text):
        return "key shape"
    without_own_urls = _ALLOWED_URL_TEXT.sub("", text)
    if re.search(r"jevlinai/", without_own_urls, re.IGNORECASE):
        return "internal name"
    if any(p.search(text) for p in LOCAL_PATHS):
        return "local path"
    if "SENTINEL" in text:
        return "sentinel"
    return url_class(text)


def tree_classes(line: str, workflow: bool = False) -> list[str]:
    """The classes of what one committed line holds (hygiene), each once. A GitHub `noreply` address is allowed
    in a workflow file (`workflow=True`)."""
    found: list[str] = []
    if email_hit(_NOREPLY.sub("", line) if workflow else line):
        found.append("email address")
    if key_shape_hit(line, allow_sentinel=True):
        found.append("key shape")
    if any(p.search(line) for p in LOCAL_PATHS):
        found.append("local path")
    return found
