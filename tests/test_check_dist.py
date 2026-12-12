"""scripts/check_dist.py on synthetic wheels and sdists: a clean pair passes, and each refused class fails."""
import importlib
import importlib.util
import io
import pathlib
import sys
import tarfile
import tempfile
import unittest
import warnings
import zipfile
from collections.abc import Mapping, Sequence
from typing import Any
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent


def load_script() -> Any:
    sys.path.insert(0, str(ROOT / "scripts"))  # check_dist imports the shared rules module from its own folder
    spec = importlib.util.spec_from_file_location("check_dist_under_test", ROOT / "scripts" / "check_dist.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_dist = load_script()
rules: Any = importlib.import_module("_rules")
SCHEME = "https" + "://"
CLEAN_README = "# jevlin\n\nSee https://docs.jevlin.ai and https://example.com/a for details.\n"


Content = str | bytes


def wheel_files(version: str = "0.1.0") -> dict[str, Content]:
    info = f"jevlin-{version}.dist-info"
    return {
        "jevlin/__init__.py": "x = 1\n",
        "jevlin/_version.py": f'__version__ = "{version}"\n',
        "jevlin/client.py": "y = 2\n",
        "jevlin/py.typed": "",
        f"{info}/METADATA": f"Metadata-Version: 2.4\nName: jevlin\nVersion: {version}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\n",
        f"{info}/RECORD": "jevlin/__init__.py,sha256=abc,6\n",
        f"{info}/top_level.txt": "jevlin\n",
        f"{info}/licenses/LICENSE": "Apache License\nhttp://www.apache.org/licenses/\n",
    }


def sdist_files(version: str = "0.1.0") -> dict[str, Content]:
    top = f"jevlin-{version}"
    return {
        f"{top}/PKG-INFO": f"Metadata-Version: 2.4\nName: jevlin\nVersion: {version}\n",
        f"{top}/pyproject.toml": "[project]\n",
        f"{top}/README.md": CLEAN_README,
        f"{top}/LICENSE": "Apache License\n",
        f"{top}/CHANGELOG.md": "# Changelog\n",
        f"{top}/MANIFEST.in": "prune tests\n",
        f"{top}/src/jevlin/__init__.py": "x = 1\n",
        f"{top}/src/jevlin/_version.py": f'__version__ = "{version}"\n',
        f"{top}/src/jevlin/py.typed": "",
        f"{top}/src/jevlin.egg-info/SOURCES.txt": "README.md\n",
    }


def _bytes(content: Content) -> bytes:
    return content if isinstance(content, bytes) else content.encode("utf-8")


def write_dist(
    directory: pathlib.Path,
    wheel_extra: Mapping[str, Content] | None = None,
    sdist_extra: Mapping[str, Content] | None = None,
    wheel_version: str = "0.1.0",
    sdist_version: str = "0.1.0",
    zip_comment: bytes = b"",
    duplicate_wheel: tuple[str, Content] | None = None,
    sdist_dirs: tuple[str, ...] | None = None,
    sdist_special: str | None = None,
    wheel_infos: Sequence[tuple[zipfile.ZipInfo, Content]] = (),
    sdist_uname: str | None = None,
) -> None:
    wheel = {**wheel_files(wheel_version), **(wheel_extra or {})}
    with zipfile.ZipFile(directory / f"jevlin-{wheel_version}-py3-none-any.whl", "w") as z:
        for name, content in wheel.items():
            z.writestr(name, _bytes(content))
        for zinfo, content in wheel_infos:
            z.writestr(zinfo, _bytes(content))
        if duplicate_wheel is not None:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                z.writestr(duplicate_wheel[0], _bytes(duplicate_wheel[1]))
        z.comment = zip_comment
    sdist = {**sdist_files(sdist_version), **(sdist_extra or {})}
    top = f"jevlin-{sdist_version}"
    dirs = sdist_dirs if sdist_dirs is not None else (top, f"{top}/src", f"{top}/src/jevlin", f"{top}/src/jevlin.egg-info")
    with tarfile.open(directory / f"jevlin-{sdist_version}.tar.gz", "w:gz") as t:
        for d in dirs:
            dinfo = tarfile.TarInfo(d)
            dinfo.type = tarfile.DIRTYPE
            t.addfile(dinfo)
        for name, content in sdist.items():
            data = _bytes(content)
            info = tarfile.TarInfo(name)
            info.size = len(data)
            if sdist_uname is not None and name.endswith("/CHANGELOG.md"):
                info.uname = sdist_uname
            t.addfile(info, io.BytesIO(data))
        if sdist_special is not None:
            link = tarfile.TarInfo(sdist_special)
            link.type = tarfile.SYMTYPE
            link.linkname = "README.md"
            t.addfile(link)


def run(directory: pathlib.Path, version: str = "0.1.0") -> list[str]:
    out: list[str] = []
    check_dist.check(directory, version, out)
    return list(out)


class CheckDistTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dist = pathlib.Path(self._tmp.name)

    def test_a_clean_pair_passes_and_every_file_is_listed(self) -> None:
        write_dist(self.dist)
        lines = run(self.dist)
        for name in list(wheel_files()) + list(sdist_files()):
            self.assertIn(name, lines)
        self.assertEqual(lines[-1], "check_dist ok: wheel 9 files, sdist 10 files")
        self.assertIn("package version: 0.1.0", lines)

    def test_each_refused_class_fails_and_never_shows_the_text(self) -> None:
        cases = {
            "sr key": "token " + "sr-" + "abcdef1234",
            "sk key": "token " + "sk-" + "abcdefghij12",
            "gh token": "token " + "ghp_" + "a" * 24,
            "AKIA": "id " + "AKIA" + "A" * 16,
            "private key": "-----BEGIN " + "RSA PRIVATE KEY-----",
            "org name": "see " + "jevlinai" + "/jevlin-python",
            "mac path": "at " + "/Users" + "/someone/x",
            "linux path": "at " + "/home" + "/someone/x",
            "config path": "at " + "~/.config" + "/x",
            "sentinel": "value " + "SENTINEL" + "KEY",
            "other host": "go to https://" + "news.test/x",
        }
        for label, text in cases.items():
            for where in ("wheel", "sdist"):
                with self.subTest(label=label, where=where):
                    with tempfile.TemporaryDirectory() as d:
                        directory = pathlib.Path(d)
                        if where == "wheel":
                            write_dist(directory, wheel_extra={"jevlin/client.py": text + "\n"})
                        else:
                            write_dist(directory, sdist_extra={"jevlin-0.1.0/README.md": text + "\n"})
                        with self.assertRaises(check_dist.CheckError) as cm:
                            run(directory)
                        message = str(cm.exception)
                        self.assertIn("refused content", message)
                        for secret_part in (text, text.split()[-1], "abcdef1234"):
                            self.assertNotIn(secret_part, message)

    def test_an_allowed_host_with_a_trailing_full_stop_and_the_apache_host_pass(self) -> None:
        write_dist(self.dist, sdist_extra={"jevlin-0.1.0/README.md": "Keys: https://platform.jevlin.ai.\nhttp://www.apache.org/x\n"})
        run(self.dist)

    def test_an_extra_file_fails(self) -> None:
        for where, extra in (
            ("wheel", {"jevlin/extra.txt": "x"}),
            ("wheel", {"tests/test_x.py": "x"}),
            ("sdist", {"jevlin-0.1.0/RELEASING.md": "x"}),
            ("sdist", {"jevlin-0.1.0/tests/test_x.py": "x"}),
            ("sdist", {"jevlin-0.1.0/scripts/check_dist.py": "x"}),
            ("sdist", {"jevlin-0.1.0/docs/search.md": "x"}),
            ("sdist", {"jevlin-0.1.0/AGENTS.md": "x"}),
            ("sdist", {"jevlin-0.1.0/CLAUDE.md": "x"}),
            ("sdist", {"jevlin-0.1.0/CONTRIBUTING.md": "x"}),
            ("wheel", {"docs/search.md": "x"}),
            ("wheel", {"jevlin/AGENTS.md": "x"}),
        ):
            with self.subTest(where=where, extra=list(extra)):
                with tempfile.TemporaryDirectory() as d:
                    directory = pathlib.Path(d)
                    if where == "wheel":
                        write_dist(directory, wheel_extra=extra)
                    else:
                        write_dist(directory, sdist_extra=extra)
                    with self.assertRaises(check_dist.CheckError) as cm:
                        run(directory)
                    self.assertIn("not on the allowed list", str(cm.exception))

    def test_the_rl_sub_package_ships_and_no_other_sub_package_does(self) -> None:
        top = "jevlin-0.1.0"
        write_dist(
            self.dist,
            wheel_extra={"jevlin/rl/__init__.py": "x = 1\n", "jevlin/rl/budget.py": "y = 2\n"},
            sdist_extra={f"{top}/src/jevlin/rl/__init__.py": "x = 1\n", f"{top}/src/jevlin/rl/budget.py": "y = 2\n"},
            sdist_dirs=(top, f"{top}/src", f"{top}/src/jevlin", f"{top}/src/jevlin/rl", f"{top}/src/jevlin.egg-info"),
        )
        lines = run(self.dist)
        self.assertIn("jevlin/rl/budget.py", lines)
        self.assertIn(f"{top}/src/jevlin/rl/budget.py", lines)
        for where, extra in (
            ("wheel", {"jevlin/other/x.py": "x"}),
            ("wheel", {"jevlin/rl/deeper/x.py": "x"}),
            ("sdist", {f"{top}/src/jevlin/other/x.py": "x"}),
        ):
            with self.subTest(where=where, extra=list(extra)):
                with tempfile.TemporaryDirectory() as d:
                    directory = pathlib.Path(d)
                    if where == "wheel":
                        write_dist(directory, wheel_extra=extra)
                    else:
                        write_dist(directory, sdist_extra=extra)
                    with self.assertRaises(check_dist.CheckError) as cm:
                        run(directory)
                    self.assertIn("not on the allowed list", str(cm.exception))

    def test_the_module_list_is_the_source_tree(self) -> None:
        package = ROOT / "src" / "jevlin"
        on_disk = {p.relative_to(package).with_suffix("").as_posix() for p in package.rglob("*.py")}
        self.assertEqual(set(check_dist.MODULES), on_disk)
        self.assertEqual(len(check_dist.MODULES), len(on_disk))

    def test_the_tool_modules_ship_and_an_unlisted_module_does_not(self) -> None:
        top = "jevlin-0.1.0"
        write_dist(
            self.dist,
            wheel_extra={"jevlin/tools.py": "x = 1\n", "jevlin/aio.py": "y = 2\n"},
            sdist_extra={f"{top}/src/jevlin/tools.py": "x = 1\n", f"{top}/src/jevlin/aio.py": "y = 2\n"},
        )
        lines = run(self.dist)
        for name in ("jevlin/tools.py", "jevlin/aio.py", f"{top}/src/jevlin/tools.py", f"{top}/src/jevlin/aio.py"):
            self.assertIn(name, lines)
        for where, extra in (
            ("wheel", {"jevlin/extra_module.py": "x"}),
            ("wheel", {"jevlin/rl/tools.py": "x"}),
            ("wheel", {"jevlin/toolsx.py": "x"}),
            ("sdist", {f"{top}/src/jevlin/extra_module.py": "x"}),
        ):
            with self.subTest(where=where, extra=list(extra)):
                with tempfile.TemporaryDirectory() as d:
                    directory = pathlib.Path(d)
                    if where == "wheel":
                        write_dist(directory, wheel_extra=extra)
                    else:
                        write_dist(directory, sdist_extra=extra)
                    with self.assertRaises(check_dist.CheckError) as cm:
                        run(directory)
                    self.assertIn("not on the allowed list", str(cm.exception))

    def test_a_version_mismatch_fails(self) -> None:
        write_dist(self.dist)
        with self.assertRaises(check_dist.CheckError):
            run(self.dist, version="0.1.1")
        with tempfile.TemporaryDirectory() as d:
            directory = pathlib.Path(d)
            write_dist(directory, sdist_version="0.1.1")
            with self.assertRaises(check_dist.CheckError):
                run(directory)

    def test_the_directory_must_hold_one_wheel_and_one_sdist(self) -> None:
        write_dist(self.dist)
        (self.dist / "stray.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(check_dist.CheckError):
            run(self.dist)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(check_dist.CheckError):
                run(pathlib.Path(d))

    def assertRefused(self, **kwargs: Any) -> str:
        with tempfile.TemporaryDirectory() as d:
            directory = pathlib.Path(d)
            write_dist(directory, **kwargs)
            with self.assertRaises(check_dist.CheckError) as cm:
                run(directory)
            return str(cm.exception)

    def test_a_member_that_is_not_utf8_fails_and_py_typed_must_be_empty(self) -> None:
        key = ("sr-" + "abcdef1234").encode()
        self.assertRefused(wheel_extra={"jevlin/client.py": b"# coding: latin-1\n# \xe9 " + key + b"\n"})
        self.assertRefused(sdist_extra={"jevlin-0.1.0/CHANGELOG.md": ("# " + "sr-" + "abcdef1234").encode("utf-16")})
        self.assertRefused(wheel_extra={"jevlin/py.typed": b"\x00" + key})
        self.assertRefused(sdist_extra={"jevlin-0.1.0/src/jevlin/py.typed": "x"})

    def test_a_refused_member_name_is_never_printed(self) -> None:
        name = "sr-" + "abcdef1234"
        message = self.assertRefused(sdist_extra={f"jevlin-0.1.0/src/jevlin.egg-info/{name}": ""})
        self.assertNotIn(name, message)
        message = self.assertRefused(wheel_extra={f"jevlin/{name}.py": "x = 1\n"})
        self.assertNotIn(name, message)
        with tempfile.TemporaryDirectory() as d:
            directory = pathlib.Path(d)
            write_dist(directory, wheel_extra={f"jevlin/{name}.py": "x = 1\n"})
            out: list[str] = []
            with self.assertRaises(check_dist.CheckError):
                check_dist.check(directory, "0.1.0", out)
            self.assertFalse(any(name in line for line in out))
            self.assertTrue(any(line.startswith("<refused name #") for line in out))

    def test_odd_names_are_refused(self) -> None:
        self.assertRefused(wheel_extra={"jevlin/client.py\n": "x = 1\n"})
        self.assertRefused(wheel_extra={"jevlin\\client.py": "x = 1\n"})
        self.assertRefused(sdist_dirs=("jevlin-0.1.0", "jevlin-0.1.0/src", "jevlin-0.1.0/src/jevlin", "jevlin-0.1.0/src/jevlin.egg-info", "jevlin-0.1.0/extra"))
        self.assertRefused(sdist_extra={"jevlin-0.1.0/src/jevlin.egg-info/other.txt": "x\n"})

    def test_duplicates_comments_and_special_members_fail(self) -> None:
        self.assertIn("twice", self.assertRefused(duplicate_wheel=("jevlin/client.py", "z = 3\n")))
        self.assertIn("comment", self.assertRefused(zip_comment=b"note"))
        self.assertIn("neither", self.assertRefused(sdist_special="jevlin-0.1.0/link"))

    def test_the_url_scan_checks_the_parsed_host(self) -> None:
        bad = (
            "see " + SCHEME + "example.com)@" + "private.invalid/page",
            "see " + SCHEME + "user@" + "example.com/x",
            "see " + SCHEME + "example.com:pw@" + "docs.jevlin.ai/x",
            "see " + SCHEME + "docs.jevlin.ai.evil" + ".test/x",
            "path /USERS" + "/me/x",
        )
        for text in bad:
            with self.subTest(text=text):
                self.assertIn("refused content", self.assertRefused(sdist_extra={"jevlin-0.1.0/README.md": text + "\n"}))
        write_dist(self.dist, sdist_extra={"jevlin-0.1.0/README.md": "(https://docs.jevlin.ai) and https://Example.com/a, ok\n"})
        run(self.dist)

    def test_versions_inside_the_artifacts_must_agree(self) -> None:
        info = "jevlin-0.1.0.dist-info/METADATA"
        self.assertIn("differ", self.assertRefused(wheel_extra={info: "Name: jevlin\nVersion: 0.1.1\n"}))
        self.assertIn("differ", self.assertRefused(wheel_extra={"jevlin/_version.py": '__version__ = "0.1.1"\n'}))
        self.assertIn("differ", self.assertRefused(sdist_extra={"jevlin-0.1.0/PKG-INFO": "Name: jevlin\nVersion: 0.1.1\n"}))
        self.assertIn(
            "differ", self.assertRefused(sdist_extra={"jevlin-0.1.0/src/jevlin/_version.py": '__version__ = "0.1.1"\n'})
        )

    def test_the_project_urls_pass_and_every_other_repository_path_is_refused(self) -> None:
        own = SCHEME + "github.com/jevlinai/jevlin-sdk-python"
        write_dist(self.dist, sdist_extra={"jevlin-0.1.0/README.md": f"Source: {own}\nIssues: {own}/issues.\n({own})\n"})
        run(self.dist)
        for text in (
            SCHEME + "github.com/jevlinai/jevlin-sdk-python/pulls",
            SCHEME + "github.com/jevlinai/other-project",
            SCHEME + "github.com/jevlinai/jevlin-sdk-python-x",
            SCHEME + "github.com/someone/jevlin-sdk-python",
            "git clone git@" + "github.com:jevlinai/jevlin-sdk-python",
        ):
            with self.subTest(text=text):
                self.assertIn("refused content", self.assertRefused(sdist_extra={"jevlin-0.1.0/README.md": text + "\n"}))

    def test_the_projects_files_on_main_pass_and_another_branch_repository_owner_or_host_is_refused(self) -> None:
        own = SCHEME + "github.com/jevlinai/jevlin-sdk-python"
        passing = (
            f"[Search]({own}/blob/main/docs/search.md) and [Run keys]({own}/blob/main/docs/run-keys.md#limits).\n"
            f"See {own}/tree/main/examples, or ({own}/tree/main/environments/jevlin_dated_search/).\n"
        )
        write_dist(self.dist, sdist_extra={"jevlin-0.1.0/README.md": passing})
        run(self.dist)
        refused = {
            "another repository": SCHEME + "github.com/jevlinai/" + "other-project/blob/main/README.md",
            "a longer repository name": own + "-x/blob/main/README.md",
            "a tag": own + "/blob/v0.2.0/README.md",
            "another branch": own + "/tree/dev/docs",
            "a branch that starts with main": own + "/blob/mainline/README.md",
            "a look-alike owner": SCHEME + "github.com/jevlinai-x/jevlin-sdk-python/blob/main/README.md",
            "another look-alike owner": SCHEME + "github.com/jevlinal/jevlin-sdk-python/blob/main/README.md",
            "another host": SCHEME + "gitlab.com/jevlinai/jevlin-sdk-python/blob/main/README.md",
            "a host that starts with github.com": SCHEME + "github.com.example.test/jevlinai/jevlin-sdk-python/blob/main/x",
            "plain http": "http" + "://github.com/jevlinai/jevlin-sdk-python/blob/main/README.md",
            "dot segments": own + "/blob/main/../../../../other-project",
            "a dot segment": own + "/blob/main/./README.md",
            "a percent-escape": own + "/blob/main/docs/%2e%2e/README.md",
            "an empty segment": own + "/blob/main//README.md",
            "a query": own + "/blob/main/README.md?plain=1",
        }
        for label, url in refused.items():
            with self.subTest(label=label):
                self.assertIn("refused content", self.assertRefused(sdist_extra={"jevlin-0.1.0/README.md": f"[x]({url})\n"}))
                self.assertIsNotNone(rules.ship_class(url))
        self.assertEqual(
            rules.url_class(SCHEME + "github.com/jevlinal/jevlin-sdk-python/blob/main/README.md"),
            "URL on a host that is not allowed",
        )

    def test_the_badges_and_the_pypi_page_pass_and_every_other_such_url_is_refused(self) -> None:
        badge = SCHEME + "img.shields.io/"
        pypi = SCHEME + "pypi.org/project/jevlin"
        passing = (
            f'<a href="{pypi}/"><img src="{badge}pypi/v/jevlin?label=pypi&color=3775a9" alt="PyPI"></a>\n'
            f'<img src="{badge}github/actions/workflow/status/jevlinai/jevlin-sdk-python/ci.yml?branch=main&label=ci">\n'
            f'<img src="{badge}badge/license-Apache--2.0-blue" alt="license"> [PyPI]({pypi})\n'
        )
        write_dist(self.dist, sdist_extra={"jevlin-0.1.0/README.md": passing})
        run(self.dist)
        refused = {
            "plain http": "http" + "://pypi.org/project/jevlin/",
            "another pypi project": SCHEME + "pypi.org/project/jevlin-x/",
            "a release page on pypi": pypi + "/0.1.0/",
            "test pypi": SCHEME + "test.pypi.org/project/jevlin/",
            "a host that starts with pypi.org": SCHEME + "pypi.org.example.test/project/jevlin",
            "a badge naming another repository": f"{badge}github/v/release/jevlinai/{'other-project'}",
            "a badge naming a longer repository name": f"{badge}github/v/release/jevlinai/jevlin-sdk-python-x",
            "a badge that carries another url": f"{badge}endpoint?url=" + SCHEME + "private.invalid/x",
            "a host that starts with img.shields.io": SCHEME + "img.shields.io.example.test/badge/x-y-blue",
            "another badge host": SCHEME + "shields.example.test/badge/x-y-blue",
        }
        for label, url in refused.items():
            with self.subTest(label=label):
                self.assertIn(
                    "refused content", self.assertRefused(sdist_extra={"jevlin-0.1.0/README.md": f'<img src="{url}">\n'})
                )
                self.assertIsNotNone(rules.ship_class(url))

    def test_the_readme_passes_the_rules_for_what_ships(self) -> None:
        lines = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual([n for n, line in enumerate(lines, 1) if rules.ship_class(line)], [])

    def test_a_bare_scheme_and_a_url_in_backticks_pass(self) -> None:
        text = "page.startswith((" + '"' + SCHEME + '", "http' + '://"))\nsee `' + SCHEME + "api.jevlin.ai` or `" + SCHEME + "docs.jevlin.ai`\n"
        write_dist(self.dist, sdist_extra={"jevlin-0.1.0/README.md": text})
        run(self.dist)

    def test_an_email_address_in_the_metadata_is_refused_unless_its_domain_is_allowed(self) -> None:
        address = "someone" + "@" + "mail-example.test"
        for where in ("wheel", "sdist"):
            for field in (f"Author-email: {address}\n", f"Maintainer-email: Name <{address}>\n", f"\nWrite to {address}\n"):
                with self.subTest(where=where, field=field):
                    if where == "wheel":
                        meta = "Name: jevlin\nVersion: 0.1.0\n" + field
                        message = self.assertRefused(wheel_extra={"jevlin-0.1.0.dist-info/METADATA": meta})
                    else:
                        meta = "Name: jevlin\nVersion: 0.1.0\n" + field
                        message = self.assertRefused(sdist_extra={"jevlin-0.1.0/PKG-INFO": meta})
                    self.assertIn("email address", message)
                    self.assertNotIn("someone", message)
        meta = "Name: jevlin\nVersion: 0.1.0\nAuthor-email: " + address + "\n"
        with mock.patch.object(rules, "ALLOWED_EMAIL_DOMAINS", frozenset({"mail-example.test"})):
            write_dist(
                self.dist,
                wheel_extra={"jevlin-0.1.0.dist-info/METADATA": meta},
                sdist_extra={"jevlin-0.1.0/PKG-INFO": meta},
            )
            run(self.dist)

    def test_adjacent_urls_are_each_parsed(self) -> None:
        passing = "(" + SCHEME + "example.com),(" + SCHEME + "docs.jevlin.ai)\n"
        write_dist(self.dist, sdist_extra={"jevlin-0.1.0/README.md": passing})
        run(self.dist)
        failing = SCHEME + "example.com/a," + SCHEME + "private.invalid/b\n"
        self.assertIn("refused content", self.assertRefused(sdist_extra={"jevlin-0.1.0/README.md": failing}))

    def test_zip_member_names_comments_and_tar_owner_fields_are_checked(self) -> None:
        key = "sr-" + "abcdef1234"
        nul = zipfile.ZipInfo("jevlin/a_b.py")
        nul.filename = "jevlin/a\0b.py"  # written with the NUL; read back, `filename` is cut there, `orig_filename` is not
        self.assertIn("control character", self.assertRefused(wheel_infos=[(nul, "x = 1\n")]))
        commented = zipfile.ZipInfo("jevlin/extra.py")
        commented.comment = key.encode()
        message = self.assertRefused(wheel_infos=[(commented, "x = 1\n")])
        self.assertIn("comment", message)
        self.assertNotIn(key, message)
        message = self.assertRefused(sdist_uname=key)
        self.assertIn("refused content", message)
        self.assertNotIn(key, message)

    def test_version_fields_are_parsed_not_searched(self) -> None:
        info = "jevlin-0.1.0.dist-info/METADATA"
        self.assertIn("differ", self.assertRefused(wheel_extra={info: "Name: jevlin\nVersion:\n\nVersion: 0.1.0\n"}))
        self.assertIn("exactly one Version", self.assertRefused(wheel_extra={info: "Name: jevlin\nVersion: 0.1.0\nVersion: 0.1.0\n"}))
        two = '__version__ = "0.1.0"\n__version__ = "0.1.1"\n'
        self.assertIn("exactly once", self.assertRefused(wheel_extra={"jevlin/_version.py": two}))
        self.assertIn("exactly once", self.assertRefused(wheel_extra={"jevlin/_version.py": "__version__ = '0.1' + '.0'\n"}))

    def test_the_package_version_is_read_from_the_source(self) -> None:
        import jevlin

        self.assertEqual(check_dist.package_version(), jevlin.__version__)


if __name__ == "__main__":
    unittest.main()
