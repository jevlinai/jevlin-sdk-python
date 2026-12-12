"""Packaging, source invariants, and the checks that the suite's own gates are really on."""
import importlib
import logging
import pathlib
import re
import socket
import sys
import tomllib
import unittest
import urllib.parse
from collections.abc import Callable
from typing import Any

import jevlin
from jevlin import Client, Secret, UrllibTransport
from tests import NetworkTripwire, tripwire_active
from tests.fakes import SENTINEL, no_proxy

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "jevlin"
sys.path.insert(0, str(ROOT / "scripts"))
rules: Any = importlib.import_module("_rules")  # the rules for what ships, which the metadata's URLs meet
FORBIDDEN_IN_SRC = (
    "subprocess",
    "curl",
    "_create_unverified_context",
    "CERT_NONE",
    "check_hostname = False",
    "set_debuglevel(",
)
# a debug level other than an explicit 0, and any assignment to a debuglevel attribute
FORBIDDEN_PATTERNS_IN_SRC = (
    re.compile(r"debuglevel\s*=(?!=)(?!\s*0\s*[,)])"),
    re.compile(r"\.\s*_?debuglevel\s*(?:=(?!=)|\+=|-=)"),
    re.compile(r"setattr\([^)]*debuglevel"),
)


def src_files() -> list[pathlib.Path]:
    return sorted(p for p in SRC.rglob("*.py"))


class PackagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_the_version_in_pyproject_is_the_packages_version(self) -> None:
        self.assertEqual(self.pyproject["project"]["version"], jevlin.__version__)
        self.assertEqual(jevlin.__version__, "0.2.1")

    def test_no_runtime_dependencies_and_the_python_floor(self) -> None:
        project = self.pyproject["project"]
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(project["requires-python"], ">=3.11")
        self.assertEqual(self.pyproject["build-system"]["build-backend"], "setuptools.build_meta")
        self.assertEqual(self.pyproject["tool"]["setuptools"]["package-data"]["jevlin"], ["py.typed"])
        mypy = self.pyproject["tool"]["mypy"]
        self.assertEqual((mypy["strict"], mypy["python_version"], mypy["mypy_path"]), (True, "3.11", "src"))
        self.assertTrue((SRC / "py.typed").is_file())

    def test_the_licence_and_the_metadata(self) -> None:
        project = self.pyproject["project"]
        self.assertEqual(project["license"], "Apache-2.0")
        self.assertEqual(project["license-files"], ["LICENSE"])
        self.assertEqual(self.pyproject["build-system"]["requires"], ["setuptools>=77"])
        self.assertEqual(project["authors"], [{"name": "Jevlin"}])
        licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertTrue(licence.lstrip().startswith("Apache License"))
        self.assertIn("Version 2.0, January 2004", licence)
        self.assertFalse((ROOT / "NOTICE").exists())

    def test_the_classifiers_are_exactly_the_list(self) -> None:
        classifiers = self.pyproject["project"]["classifiers"]
        self.assertEqual(
            classifiers,
            [
                "Development Status :: 3 - Alpha",
                "Framework :: AsyncIO",
                "Intended Audience :: Developers",
                "Intended Audience :: Science/Research",
                "Operating System :: OS Independent",
                "Programming Language :: Python :: 3",
                "Programming Language :: Python :: 3 :: Only",
                "Programming Language :: Python :: 3.11",
                "Programming Language :: Python :: 3.12",
                "Programming Language :: Python :: 3.13",
                "Programming Language :: Python :: 3.14",
                "Programming Language :: Python :: 3.15",
                "Topic :: Internet :: WWW/HTTP :: Indexing/Search",
                "Topic :: Scientific/Engineering :: Artificial Intelligence",
                "Typing :: Typed",
            ],
        )
        self.assertFalse(any(c.startswith(("Private ::", "License ::")) for c in classifiers))

    def test_the_project_urls_are_the_public_hosts_and_the_projects_own_repository(self) -> None:
        urls = self.pyproject["project"]["urls"]
        self.assertEqual(
            urls,
            {
                "Homepage": "https://jevlin.ai",
                "Documentation": "https://docs.jevlin.ai",
                "API reference": "https://docs.jevlin.ai/api",
                "Source": "https://github.com/jevlinai/jevlin-sdk-python",
                "Issues": "https://github.com/jevlinai/jevlin-sdk-python/issues",
                "Changelog": "https://github.com/jevlinai/jevlin-sdk-python/blob/main/CHANGELOG.md",
            },
        )
        hosts = {"api.jevlin.ai", "jevlin.ai", "docs.jevlin.ai", "platform.jevlin.ai", "example.com", "example.org",
                 "www.apache.org", "json-schema.org"}
        for name, value in urls.items():
            if name in ("Source", "Issues", "Changelog"):
                self.assertEqual(urllib.parse.urlsplit(value).hostname, "github.com")
                self.assertIsNone(rules.url_class(value))
            else:
                self.assertIn(urllib.parse.urlsplit(value).hostname, hosts)
                self.assertNotIn("github.com", value)

    def test_the_manifest_prunes_what_must_not_ship(self) -> None:
        lines = (ROOT / "MANIFEST.in").read_text(encoding="utf-8").splitlines()
        for line in ("prune tests", "prune examples", "prune .github", "prune scripts", "include LICENSE CHANGELOG.md"):
            self.assertIn(line, lines)
        self.assertIn("exclude requirements-*.txt RELEASING.md", lines)

    def test_the_guides_and_the_contributor_files_never_ship_and_the_readme_does(self) -> None:
        lines = (ROOT / "MANIFEST.in").read_text(encoding="utf-8").splitlines()
        self.assertIn("prune docs", lines)
        self.assertIn("exclude AGENTS.md CLAUDE.md CONTRIBUTING.md", lines)
        # the README is still the long description, so it ships in the sdist and in the metadata
        self.assertEqual(self.pyproject["project"]["readme"], "README.md")
        for line in lines:
            if line.startswith(("exclude", "prune", "global-exclude", "recursive-exclude")):
                self.assertNotIn("README", line)

    def test_the_release_requirements_are_pinned(self) -> None:
        self.assertEqual((ROOT / "requirements-release.txt").read_text(encoding="utf-8"), "build==1.6.1\ntwine==7.0.0\n")

    def test_every_action_in_both_workflows_is_pinned_to_a_sha(self) -> None:
        for name in ("ci.yml", "release.yml"):
            text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
            uses = re.findall(r"(?m)^\s*-?\s*uses:\s*(\S+)", text)
            self.assertTrue(uses, name)
            for use in uses:
                with self.subTest(workflow=name, use=use):
                    self.assertRegex(use, r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$")

    def test_the_release_workflow_has_no_secret_and_id_token_only_in_the_publish_jobs(self) -> None:
        text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertNotIn("secrets.", text)
        self.assertNotRegex(text, r"(?m)^\s*password:")
        self.assertIn("permissions:\n  contents: read", text)
        jobs = re.split(r"(?m)^  (?=[a-z][a-z0-9-]*:\s*$)", text.split("\njobs:\n", 1)[1])
        by_name = {j.split(":", 1)[0]: j for j in jobs if j.strip()}
        self.assertEqual(sorted(by_name), ["build", "publish-pypi", "publish-testpypi"])
        for name, body in by_name.items():
            with self.subTest(job=name):
                self.assertEqual("id-token: write" in body, name.startswith("publish-"))
        self.assertEqual(text.count("id-token: write"), 2)
        self.assertEqual(text.count("pypa/gh-action-pypi-publish@"), 2)
        self.assertNotIn("push:\n    branches", text)

    def test_the_publish_jobs_and_the_tag_check_are_guarded_by_their_events(self) -> None:
        text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        jobs = re.split(r"(?m)^  (?=[a-z][a-z0-9-]*:\s*$)", text.split("\njobs:\n", 1)[1])
        by_name = {j.split(":", 1)[0]: j for j in jobs if j.strip()}

        def job_conditions(body: str) -> list[str]:
            # a job-level `if:` sits at four spaces; a step-level `if:` at eight
            return re.findall(r"(?m)^    if: (.+)$", body)

        self.assertEqual(
            job_conditions(by_name["publish-pypi"]),
            ["github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')"],
        )
        self.assertEqual(job_conditions(by_name["publish-testpypi"]), ["github.event_name == 'workflow_dispatch'"])
        self.assertEqual(job_conditions(by_name["build"]), [])
        self.assertIn("needs: build", by_name["publish-pypi"])
        self.assertIn("needs: build", by_name["publish-testpypi"])
        steps = re.split(r"(?m)^      - ", by_name["build"])
        tag_steps = [s for s in steps if s.startswith("name: the tag matches the package version")]
        self.assertEqual(len(tag_steps), 1)
        self.assertIn(
            "        if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')\n", tag_steps[0]
        )
        self.assertIn('test "$TAG" = "v$version"', tag_steps[0])
        # the other build steps carry no condition: they run for a tag and for a manual run alike
        self.assertEqual(sum(s.count("\n        if:") for s in steps), 1)
        self.assertIn("tags: [\"v*\"]", text)
        self.assertIn("workflow_dispatch:", text)

    def test_ci_workflow_has_three_jobs_and_no_publishing(self) -> None:
        text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        for word in ("publish", "pypi", "id-token", "secrets."):
            self.assertNotIn(word, text.lower())
        self.assertIn("scripts/check_dist.py dist", text)
        self.assertIn("run: python scripts/check_hygiene.py", text)
        self.assertRegex(text, r"(?m)^  hygiene:\n    name: hygiene\n")
        self.assertIn("twine check --strict dist/*", text)
        self.assertIn("permissions:\n  contents: read", text)
        self.assertIn('python: ["3.11", "3.12", "3.13", "3.14", "3.15"]', text)
        self.assertIn("mypy --strict src tests", text)
        self.assertEqual((ROOT / "requirements-dev.txt").read_text(encoding="utf-8"), "mypy==1.15.0\n")


class SourceInvariantTests(unittest.TestCase):
    def test_the_forbidden_tokens_appear_nowhere_in_src(self) -> None:
        for path in src_files():
            text = path.read_text(encoding="utf-8")
            for token in FORBIDDEN_IN_SRC:
                with self.subTest(path=path.name, token=token):
                    self.assertNotIn(token, text)

    def test_no_debug_level_but_an_explicit_zero_in_src(self) -> None:
        for path in src_files():
            text = path.read_text(encoding="utf-8")
            for pattern in FORBIDDEN_PATTERNS_IN_SRC:
                with self.subTest(path=path.name, pattern=pattern.pattern):
                    self.assertIsNone(pattern.search(text))
        self.assertIn("HTTPSHandler(debuglevel=0, ", (SRC / "transport.py").read_text(encoding="utf-8"))

    def test_the_debug_level_patterns_catch_what_they_should(self) -> None:
        def flagged(line: str) -> bool:
            return any(p.search(line) for p in FORBIDDEN_PATTERNS_IN_SRC)

        for bad in (
            "HTTPSHandler(debuglevel=1, context=c)",
            "HTTPHandler(debuglevel = 2)",
            "HTTPSHandler(debuglevel=None)",
            "HTTPSHandler(debuglevel=0.5)",
            "HTTPSHandler(debuglevel=01)",
            "conn.debuglevel = 1",
            "handler._debuglevel = 1",
            "http.client.HTTPConnection.debuglevel += 1",
            'setattr(h, "debuglevel", 1)',
        ):
            with self.subTest(bad=bad):
                self.assertTrue(flagged(bad))
        for good in ("HTTPSHandler(debuglevel=0, context=c)", "HTTPHandler(debuglevel=0)", "if h.debuglevel == 0:"):
            with self.subTest(good=good):
                self.assertFalse(flagged(good))

    def test_no_print_and_no_rl_import_in_src(self) -> None:
        for path in src_files():
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotRegex(text, r"(?m)^\s*print\(")
                self.assertNotRegex(text, r"jevlin\.rl|from \.rl|import rl\b")

    def test_retry_after_is_parsed_in_one_module_and_slept_in_one_place(self) -> None:
        defs = [p.name for p in src_files() if "def parse_retry_after" in p.read_text(encoding="utf-8")]
        self.assertEqual(defs, ["retry.py"])
        for path in src_files():
            if path.name != "retry.py":
                self.assertNotIn("_RETRY_AFTER", path.read_text(encoding="utf-8"), path.name)
        text = (SRC / "client.py").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"self\._sleep_fn\(", text)), 1)
        for path in src_files():
            self.assertNotIn("time.sleep(", path.read_text(encoding="utf-8"), path.name)

    def test_the_package_logger_has_a_null_handler(self) -> None:
        handlers = logging.getLogger("jevlin").handlers
        self.assertTrue(any(isinstance(h, logging.NullHandler) for h in handlers))

    def test_dependencies_are_the_standard_library(self) -> None:
        imported: set[str] = set()
        for path in src_files():
            for m in re.finditer(r"(?m)^(?:from|import)\s+([A-Za-z_][A-Za-z0-9_]*)", path.read_text(encoding="utf-8")):
                imported.add(m.group(1))
        third_party = {name for name in imported if name not in sys.stdlib_module_names and name != "jevlin"}
        self.assertEqual(third_party, set())


class SuiteGateTests(unittest.TestCase):
    def test_the_network_tripwire_is_active_for_the_whole_suite(self) -> None:
        self.assertTrue(tripwire_active())
        with self.assertRaises(NetworkTripwire):
            socket.create_connection(("127.0.0.1", 9), timeout=0.1)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            with self.assertRaises(NetworkTripwire):
                s.connect(("127.0.0.1", 9))

    def test_a_socket_pair_works_and_a_connection_still_raises(self) -> None:
        # the tripwire is lifted for socket.socketpair alone (Windows builds the pair over loopback)
        left, right = socket.socketpair()
        with left, right:
            left.sendall(b"x")
            self.assertEqual(right.recv(1), b"x")
        self.assertTrue(tripwire_active())
        with self.assertRaises(NetworkTripwire):
            socket.create_connection(("127.0.0.1", 9), timeout=0.1)

    def test_a_tripwire_raised_inside_the_transport_reaches_the_test(self) -> None:
        # the transport turns every Exception into a response; the tripwire must get past that catch-all
        self.assertFalse(issubclass(NetworkTripwire, Exception))
        with no_proxy():
            with self.assertRaises(NetworkTripwire):
                UrllibTransport().request("GET", "https://api.jevlin.ai/healthz", headers={}, body=None, timeout_s=5.0)
            with self.assertRaises(NetworkTripwire):
                Client("https://api.jevlin.ai", Secret(SENTINEL)).search("q")
        with self.assertRaises(NetworkTripwire):  # through the proxy handler too (HTTPS_PROXY in the test command)
            UrllibTransport().request("GET", "https://api.jevlin.ai/healthz", headers={}, body=None, timeout_s=5.0)

    def test_the_tripwire_stops_name_lookups_too(self) -> None:
        lookups: list[tuple[str, Callable[[], object]]] = [
            # "localhost" resolves from the hosts file: without the tripwire this test still sends nothing out
            ("getaddrinfo", lambda: socket.getaddrinfo("localhost", 443)),
            ("gethostbyname", lambda: socket.gethostbyname("localhost")),
            ("gethostbyname_ex", lambda: socket.gethostbyname_ex("localhost")),
        ]
        for name, call in lookups:
            with self.subTest(name):
                with self.assertRaises(NetworkTripwire):
                    call()

    def test_the_typecheck_file_exists_and_carries_its_own_unused_ignore_trap(self) -> None:
        text = (ROOT / "tests" / "typecheck" / "evidence_use.py").read_text(encoding="utf-8")
        self.assertIn("# type: ignore[assignment]", text)
        self.assertIn("warn_unused_ignores", (ROOT / "pyproject.toml").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
