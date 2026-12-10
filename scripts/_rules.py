"""The refusal rules shared by check_dist.py (what ships) and check_hygiene.py (what is committed).

Standard library only. A rule reports a class label, never the text that matched.

Internal names are matched by hash, so this public file does not carry the names it refuses. The normal form of
a text: lowercase it, split it on runs of anything but a-z and 0-9, and hash each token and each window of two
and three consecutive tokens, joined by one space (SHA-256, hex). So `a-b-c`, `a_b_c`, `A B C` and `x.a.b.c`
all hit a name stored as the hash of `a b c`.
"""
import hashlib
import re
import urllib.parse

# SHA-256 of the space-joined normal form of each refused internal name (see `name_hash`)
NAME_HASHES: frozenset[str] = frozenset(
    {
        "db7dc274e8d7634fe4858d6028af4a3b7786c8df9694949a40b12aba17d3a98d",
        "7723089cc7bae90fbc221a678dcea1136824fef22b1d76ed87d8cbbab2d25ba1",
        "bee573f3b8c8a1a562612b83ab7bde3ef6bf2efb068a8c0aef858e8068818bef",
        "e5a0fa262eac0d13f8b86b31c733fd8691ebb93d0fd8e0a7a061da681e5916fc",
        "2ff8ddd61f5e0a0c72ad9390b7c448e32b5055707f1be2e65a361b24f2a180ce",
        "5417dcf3515cce99d317b6d1e22915f647f195e0f1cd9578534cf18a6d353895",
    }
)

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
    }
)
# the only URLs on another host that may ship: the project's own repository and its issue list
ALLOWED_URLS = frozenset(
    {
        "https://github.com/jevlinai/jevlin-sdk-python",
        "https://github.com/jevlinai/jevlin-sdk-python/issues",
    }
)
_ALLOWED_URL_TEXT = re.compile(
    "(?:" + "|".join(re.escape(u) for u in sorted(ALLOWED_URLS, key=len, reverse=True)) + r")(?![A-Za-z0-9_/-])"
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


def normal_form(name: str) -> str:
    return " ".join(t for t in re.split(r"[^a-z0-9]+", name.lower()) if t)


def name_hash(name: str) -> str:
    """The hash that goes in NAME_HASHES. Pass a name on the command line only on your own machine, and never
    commit it."""
    return hashlib.sha256(normal_form(name).encode("utf-8")).hexdigest()


def hashed_name_hit(text: str) -> bool:
    """True if a token, or two or three consecutive tokens, of `text` hash to a refused internal name."""
    tokens = [t for t in re.split(r"[^a-z0-9]+", text.lower()) if t]
    hashes = NAME_HASHES
    for size in (1, 2, 3):
        for i in range(len(tokens) - size + 1):
            if hashlib.sha256(" ".join(tokens[i : i + size]).encode("utf-8")).hexdigest() in hashes:
                return True
    return False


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
            if trimmed.rstrip("/") in ALLOWED_URLS:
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
    if hashed_name_hit(text):
        return "internal name"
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
    if hashed_name_hit(line):
        found.append("internal name")
    if any(p.search(line) for p in LOCAL_PATHS):
        found.append("local path")
    return found
