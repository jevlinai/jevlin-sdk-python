"""List every file in the wheel and the sdist under a dist/ directory, and refuse what must not ship.

Standard library only. Usage: python scripts/check_dist.py dist

The directory holds exactly one wheel and one sdist. The check prints each artifact's files, the package
version and the version in each artifact's name (all must be equal), and fails on a file outside the allowed
lists, on any path under an `environments/` folder, or on text in a refused class. A failure names the file and
the class, never the matched text.
"""
import ast
import email.parser
import pathlib
import re
import sys
import tarfile
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _rules  # noqa: E402  (the shared refusal rules, next to this file)

ROOT = pathlib.Path(__file__).resolve().parent.parent
_EGG_INFO_FILES = ("PKG-INFO", "SOURCES.txt", "dependency_links.txt", "top_level.txt")
# every module that ships, under jevlin/ (tests keep this list equal to the modules in src/jevlin)
MODULES = (
    "__init__",
    "_version",
    "account",
    "aio",
    "client",
    "errors",
    "evidence",
    "guard",
    "keys",
    "retry",
    "rollouts",
    "run_keys",
    "timeutil",
    "tools",
    "traces",
    "transport",
    "types",
    "rl/__init__",
    "rl/budget",
    "rl/limiter",
    "rl/tags",
)
_MODULE = "(?:" + "|".join(re.escape(m) for m in MODULES) + r")\.py"


class CheckError(Exception):
    """The reason an artifact is refused. Never holds matched text or a refused name."""


def version_from_source(text: str, what: str) -> str:
    """The one string literal assigned to `__version__` in `text`, parsed with ast and never executed."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        raise CheckError(f"{what}: not parseable as Python") from None
    values: list[ast.expr | None] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(isinstance(x, ast.Name) and x.id == "__version__" for x in node.targets):
            values.append(node.value)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name):
            if node.target.id == "__version__":
                values.append(getattr(node, "value", None))
    if len(values) != 1 or not isinstance(values[0], ast.Constant) or not isinstance(values[0].value, str):
        raise CheckError(f"{what}: __version__ must be assigned exactly once, to a string literal")
    return values[0].value


def package_version(root: pathlib.Path = ROOT) -> str:
    return version_from_source((root / "src" / "jevlin" / "_version.py").read_text(encoding="utf-8"), "_version.py")


def version_from_headers(text: str, what: str) -> str:
    """The one `Version` field of a core metadata file's headers (up to the first blank line)."""
    message = email.parser.HeaderParser().parsestr(text)
    found = message.get_all("Version") or []
    if len(found) != 1:
        raise CheckError(f"{what}: exactly one Version field is required")
    return str(found[0]).strip()


def _wheel_allowed(version: str) -> re.Pattern[str]:
    info = re.escape(f"jevlin-{version}.dist-info")
    return re.compile(
        rf"jevlin/{_MODULE}|jevlin/py\.typed|{info}/(?:METADATA|WHEEL|RECORD|top_level\.txt|licenses/LICENSE)"
    )


def _sdist_allowed(version: str) -> re.Pattern[str]:
    top = re.escape(f"jevlin-{version}")
    egg = "|".join(re.escape(n) for n in _EGG_INFO_FILES)
    return re.compile(
        rf"{top}/(?:PKG-INFO|pyproject\.toml|setup\.cfg|README\.md|LICENSE|CHANGELOG\.md|MANIFEST\.in"
        rf"|src/jevlin/{_MODULE}|src/jevlin/py\.typed|src/jevlin\.egg-info/(?:{egg}))"
    )


def _sdist_dirs(version: str) -> frozenset[str]:
    top = f"jevlin-{version}"
    return frozenset({top, f"{top}/src", f"{top}/src/jevlin", f"{top}/src/jevlin/rl", f"{top}/src/jevlin.egg-info"})


def refused_class(text: str) -> str | None:
    """The class of the first refused shape in `text`, or None. Never returns matched text."""
    return _rules.ship_class(text)


def _bad_name(name: str) -> bool:
    return not name or "\\" in name or any(ord(c) < 0x20 or ord(c) == 0x7F for c in name)


def _in_environments(name: str) -> bool:
    """True when a member is, or lies under, a folder named `environments`: each environment is a project of its
    own and never ships in the package."""
    return "environments" in name.rstrip("/").split("/")


class Member:
    """One archive member: its name, its bytes, whether it is a directory, and other text it carries."""

    def __init__(self, name: str, data: bytes, is_dir: bool, extra: tuple[str, ...] = ()) -> None:
        self.name = name
        self.data = data
        self.is_dir = is_dir
        self.extra = extra


def _read_wheel(path: pathlib.Path) -> list[Member]:
    out: list[Member] = []
    with zipfile.ZipFile(path) as z:
        if z.comment:
            raise CheckError("wheel: the archive has a comment")
        infos = z.infolist()
        for n, info in enumerate(infos, start=1):
            if _bad_name(info.orig_filename):
                raise CheckError(f"wheel: member #{n}: a name with a control character or a backslash")
            if info.comment:
                raise CheckError(f"wheel: member #{n}: the member has a comment")
        for info in infos:
            out.append(Member(info.orig_filename, b"" if info.is_dir() else z.read(info), info.is_dir()))
    return out


def _read_sdist(path: pathlib.Path) -> list[Member]:
    out: list[Member] = []
    with tarfile.open(path, "r:gz") as t:
        for member in t.getmembers():
            extra = (member.uname, member.gname, member.linkname, *member.pax_headers.keys(), *member.pax_headers.values())
            if member.isdir():
                out.append(Member(member.name, b"", True, extra))
            elif member.isfile():
                handle = t.extractfile(member)
                if handle is None:
                    raise CheckError("sdist: a member cannot be read")
                out.append(Member(member.name, handle.read(), False, extra))
            else:
                raise CheckError("sdist: a member is neither a regular file nor a directory")
    return out


def _names(label: str, members: list[Member]) -> list[str]:
    """The names to print, in order: a refused name is `<refused name #n>`. Raises on a duplicate."""
    seen: set[str] = set()
    printed: list[str] = []
    for n, m in enumerate(sorted(members, key=lambda x: x.name), start=1):
        if m.name in seen:
            raise CheckError(f"{label}: a member name occurs twice")
        seen.add(m.name)
        printed.append(f"<refused name #{n}>" if _bad_name(m.name) or refused_class(m.name) else m.name)
    return printed


def _check_members(label: str, members: list[Member], allowed: re.Pattern[str], dirs: frozenset[str]) -> None:
    for n, m in enumerate(sorted(members, key=lambda x: x.name), start=1):
        if _bad_name(m.name):
            raise CheckError(f"{label}: <refused name #{n}>: a name with a control character or a backslash")
        found = refused_class(m.name)
        if found is not None:
            raise CheckError(f"{label}: <refused name #{n}>: refused content in the name ({found})")
        for text in m.extra:
            found = refused_class(text)
            if found is not None:
                raise CheckError(f"{label}: member #{n}: refused content in its header fields ({found})")
        if _in_environments(m.name):
            raise CheckError(f"{label}: {m.name}: an environments/ path, which never ships")
        if "examples" in m.name.split("/"):
            raise CheckError(f"{label}: {m.name}: examples/ must not ship in an artifact")
        if m.is_dir:
            if m.name not in dirs:
                raise CheckError(f"{label}: {m.name}: directory is not on the allowed list")
            continue
        if allowed.fullmatch(m.name) is None:
            raise CheckError(f"{label}: {m.name}: file is not on the allowed list")
        if m.name.endswith("/py.typed"):
            if m.data:
                raise CheckError(f"{label}: {m.name}: py.typed is not empty")
            continue
        try:
            text = m.data.decode("utf-8")
        except UnicodeDecodeError:
            raise CheckError(f"{label}: {m.name}: not UTF-8 text") from None
        found = refused_class(text)
        if found is not None:
            raise CheckError(f"{label}: {m.name}: refused content ({found})")
        if m.name.rsplit("/", 1)[-1] in ("METADATA", "PKG-INFO") and _rules.email_hit(text):
            raise CheckError(f"{label}: {m.name}: refused content (email address)")


def _member_text(members: list[Member], name: str) -> str:
    for m in members:
        if m.name == name:
            return m.data.decode("utf-8")
    raise CheckError(f"{name}: missing")


def check(dist: pathlib.Path, version: str, out: list[str]) -> None:
    """Check `dist`; append the report lines to `out`. Raises CheckError on the first problem."""
    wheels = sorted(dist.glob("*.whl"))
    sdists = sorted(dist.glob("*.tar.gz"))
    others = sorted(p.name for p in dist.iterdir() if p not in wheels and p not in sdists)
    if len(wheels) != 1 or len(sdists) != 1 or others:
        raise CheckError("dist/ must hold exactly one wheel and one sdist, and nothing else")
    wheel, sdist = wheels[0], sdists[0]
    wm = re.fullmatch(r"jevlin-([^-]+)-py3-none-any\.whl", wheel.name)
    sm = re.fullmatch(r"jevlin-(.+)\.tar\.gz", sdist.name)
    if wm is None or sm is None:
        raise CheckError("an artifact name is not jevlin-<version> in the expected form")
    wheel_members = _read_wheel(wheel)
    sdist_members = _read_sdist(sdist)
    out.append(f"package version: {version}")
    out.append(f"wheel name version: {wm.group(1)}")
    out.append(f"sdist name version: {sm.group(1)}")
    wheel_count = sum(1 for m in wheel_members if not m.is_dir)
    sdist_count = sum(1 for m in sdist_members if not m.is_dir)
    out.append(f"== wheel {wheel.name} ({wheel_count} files)")
    out.extend(_names("wheel", wheel_members))
    out.append(f"== sdist {sdist.name} ({sdist_count} files)")
    out.extend(_names("sdist", sdist_members))
    _check_members("wheel", wheel_members, _wheel_allowed(version), frozenset())
    _check_members("sdist", sdist_members, _sdist_allowed(version), _sdist_dirs(version))
    top = f"jevlin-{version}"
    versions = {
        "package": version,
        "wheel name": wm.group(1),
        "sdist name": sm.group(1),
        "wheel METADATA": version_from_headers(_member_text(wheel_members, f"{top}.dist-info/METADATA"), "wheel METADATA"),
        "wheel _version.py": version_from_source(_member_text(wheel_members, "jevlin/_version.py"), "wheel _version.py"),
        "sdist PKG-INFO": version_from_headers(_member_text(sdist_members, f"{top}/PKG-INFO"), "sdist PKG-INFO"),
        "sdist _version.py": version_from_source(
            _member_text(sdist_members, f"{top}/src/jevlin/_version.py"), "sdist _version.py"
        ),
    }
    if len(set(versions.values())) != 1:
        raise CheckError("versions differ: " + ", ".join(sorted(k for k, v in versions.items() if v != version)))
    out.append(f"check_dist ok: wheel {wheel_count} files, sdist {sdist_count} files")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_dist.py DIST_DIR", file=sys.stderr)
        return 2
    lines: list[str] = []
    try:
        check(pathlib.Path(argv[1]), package_version(), lines)
    except CheckError as exc:
        print("\n".join(lines))
        print(f"check_dist FAILED: {exc}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
