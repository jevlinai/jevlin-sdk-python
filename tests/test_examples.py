"""The framework examples: each compiles, pins its framework, takes no model-set cutoff, and the veRL tool config
is the tool layer's own schemas. Standard library only: no framework is imported, and only the offline scorer in
`audit_answers` is run."""
import ast
import importlib.util
import json
import os
import pathlib
import py_compile
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from typing import Any

from jevlin.tools import definitions
from tests.test_check_dist import check_dist, run, write_dist

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
AUDIT = EXAMPLES / "audit_answers"  # not a framework example: it has tests of its own, run below
AUDIT_FILES = {"README.md", "attempts.jsonl", "audit.py", "expected-output.txt", "items.json", "record_with_jevlin.py", "test_example.py"}
SOURCES = sorted(p for p in EXAMPLES.rglob("*.py") if AUDIT not in p.parents)
PINNED = {
    "openai_tools.py": "openai",
    "mcp_server.py": "mcp",
    "trl_grpo_tools.py": "trl",
    "jevlin_tool.py": "verl",
}
FORBIDDEN = frozenset({"as_of", "date", "cutoff", "provider"})
LIFECYCLE = frozenset({"execute", "create", "release", "calc_reward", "reset", "get_reward"})  # not model-facing
_BLOCK = re.compile(r"(?m)^# /// (?P<type>[a-zA-Z0-9-]+)$\s(?P<content>(^#(| .*)$\s)+)^# ///$")


def header_problems(name: str, text: str) -> list[str]:
    """What is wrong with a file's PEP 723 header: missing, unparsable, no Python floor, or an unpinned framework."""
    blocks = [m for m in _BLOCK.finditer(text) if m.group("type") == "script"]
    if len(blocks) != 1:
        return ["needs exactly one script block"]
    body = "".join(line[2:] if line.startswith("# ") else line[1:] for line in blocks[0].group("content").splitlines(True))
    try:
        data = tomllib.loads(body)
    except tomllib.TOMLDecodeError:
        return ["the block is not TOML"]
    problems = []
    if not str(data.get("requires-python", "")).startswith(">="):
        problems.append("no python floor")
    deps = [str(d) for d in data.get("dependencies", [])]
    if not any(re.fullmatch(rf"{PINNED[name]}==\d+(\.\d+)+", d) for d in deps):
        problems.append(f"{PINNED[name]} is not pinned with ==")
    if not any(d.startswith("jevlin>=") for d in deps):
        problems.append("jevlin has no minimum version")
    return problems


def tool_surface_problems(text: str) -> list[str]:
    """A public method of a class (the model-facing surface) with a forbidden argument name, or a schema written by hand."""
    problems = []
    tree = ast.parse(text)
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        for fn in (n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
            if fn.name.startswith("_") or fn.name in LIFECYCLE:
                continue
            args = fn.args
            names = {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs}
            if names & FORBIDDEN:
                problems.append(f"{cls.name}.{fn.name} takes {sorted(names & FORBIDDEN)}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and node.value in ("properties", "input_schema"):
            problems.append("a schema is written by hand")
    return problems


def mcp_list_problems(text: str) -> list[str]:
    """The MCP example builds each `Tool` only from `definitions("mcp")` items, and defines no schema of its own."""
    problems = []
    if 'definitions("mcp")' not in text:
        problems.append("the tool list does not come from definitions(\"mcp\")")
    for call in (n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Call)):
        if isinstance(call.func, ast.Name) and call.func.id == "Tool":
            for kw in call.keywords:
                v = kw.value
                if not (isinstance(v, ast.Subscript) and isinstance(v.value, ast.Name) and v.value.id == "d"):
                    problems.append(f"Tool({kw.arg}=...) is not taken from a definition")
    return problems


def call_site_problems(text: str) -> list[str]:
    """Each `.call(` site is inside a `try` whose handlers use the exception only as `type(exc).__name__`."""
    tree = ast.parse(text)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    problems = []
    sites = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "call"]
    if not sites:
        problems.append("no .call( site found")
    for site in sites:
        node: ast.AST = site
        guarded: ast.Try | None = None
        while node in parents:
            child, node = node, parents[node]
            if isinstance(node, ast.Try) and child in node.body:
                guarded = node
                break
        if guarded is None or not any(h.type is not None for h in guarded.handlers):
            problems.append(f"line {site.lineno}: not inside a try with an except")
            continue
        for handler in guarded.handlers:
            for inner in ast.walk(handler):
                if isinstance(inner, ast.Name) and inner.id == handler.name:
                    parent = parents[inner]
                    grand = parents.get(parent)
                    is_type_name = (
                        isinstance(parent, ast.Call)
                        and isinstance(parent.func, ast.Name)
                        and parent.func.id == "type"
                        and isinstance(grand, ast.Attribute)
                        and grand.attr == "__name__"
                    )
                    is_class_test = (  # isinstance(exc, SomeError) reads no text
                        isinstance(parent, ast.Call) and isinstance(parent.func, ast.Name) and parent.func.id == "isinstance"
                    )
                    ok = is_type_name or is_class_test
                    if not ok:
                        problems.append(f"line {inner.lineno}: the exception is used beyond its type name")
    return problems


def load_generator() -> Any:
    spec = importlib.util.spec_from_file_location("gen_tool_config_under_test", EXAMPLES / "verl" / "gen_tool_config.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")  # a Windows checkout may convert line endings


class AuditAnswersTests(unittest.TestCase):
    """`examples/audit_answers`: a scorer that runs offline, and one file that uses this client."""

    def python(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), NO_PROXY="127.0.0.1", no_proxy="127.0.0.1", PYTHONIOENCODING="utf-8")
        return subprocess.run([sys.executable, "-B", *args], cwd=AUDIT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)

    def test_its_own_tests_pass_with_this_client(self) -> None:
        done = self.python("-m", "unittest")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(done.stderr, r"Ran [1-9]\d* tests")
        self.assertNotIn("skipped", done.stderr)  # its Jevlin tests skip only when the client is missing

    def test_the_scorer_needs_no_package_and_prints_the_report_it_promises(self) -> None:
        done = self.python("-I", "-S", "audit.py")  # no installed package, no PYTHONPATH: the standard library alone
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(done.stdout, read(AUDIT / "expected-output.txt"))

    def test_the_folder_holds_only_the_known_files(self) -> None:
        self.assertEqual({p.name for p in AUDIT.iterdir() if p.name != "__pycache__"}, AUDIT_FILES)


class ExampleTests(unittest.TestCase):
    def test_every_example_file_is_known_and_compiles(self) -> None:
        self.assertEqual({p.name for p in SOURCES}, set(PINNED) | {"gen_tool_config.py"})
        with tempfile.TemporaryDirectory() as tmp:
            for n, path in enumerate(SOURCES):
                with self.subTest(path=path.name):
                    py_compile.compile(str(path), cfile=str(pathlib.Path(tmp) / f"{n}.pyc"), doraise=True)

    def test_each_header_parses_and_pins_its_framework(self) -> None:
        for path in SOURCES:
            if path.name in PINNED:
                with self.subTest(path=path.name):
                    self.assertEqual(header_problems(path.name, read(path)), [])

    def test_an_unpinned_or_broken_header_is_caught(self) -> None:
        good = read(EXAMPLES / "openai_tools.py")
        self.assertNotEqual(header_problems("openai_tools.py", good.replace("openai==3.66.0", "openai")), [])
        self.assertNotEqual(header_problems("openai_tools.py", good.replace("openai==3.66.0", "openai>=3.66.0")), [])
        self.assertNotEqual(header_problems("openai_tools.py", good.replace('requires-python = ">=3.11"', "requires-python = ")), [])
        self.assertNotEqual(header_problems("openai_tools.py", good.replace("# /// script\n", "", 1)), [])

    def test_the_size_limit(self) -> None:
        for path in SOURCES:
            with self.subTest(path=path.name):
                self.assertLessEqual(len(read(path).splitlines()), 120)

    def test_no_tool_takes_a_date_a_cutoff_or_a_provider(self) -> None:
        for path in SOURCES:
            with self.subTest(path=path.name):
                self.assertEqual(tool_surface_problems(read(path)), [])
        trl = read(EXAMPLES / "trl_grpo_tools.py")
        mutated = trl.replace("async def search(self, query: str)", "async def search(self, query: str, as_of: str)")
        self.assertNotEqual(mutated, trl)
        self.assertNotEqual(tool_surface_problems(mutated), [])
        self.assertNotEqual(tool_surface_problems(trl + '\nSCHEMA = {"properties": {}}\n'), [])

    def test_the_tool_schemas_have_no_forbidden_property(self) -> None:
        for style in ("openai", "anthropic", "mcp"):
            for definition in definitions(style):
                text = repr(definition)
                for name in FORBIDDEN:
                    self.assertNotIn(f"'{name}'", text)

    def test_the_mcp_tool_list_comes_only_from_the_tool_layer(self) -> None:
        text = read(EXAMPLES / "mcp_server.py")
        self.assertEqual(mcp_list_problems(text), [])
        self.assertNotEqual(mcp_list_problems(text.replace('definitions("mcp")', 'definitions("openai")')), [])
        self.assertNotEqual(mcp_list_problems(text.replace('input_schema=d["inputSchema"]', 'input_schema={"type": "object"}')), [])

    def test_no_exception_text_reaches_the_model(self) -> None:
        for path in (EXAMPLES / "mcp_server.py", EXAMPLES / "trl_grpo_tools.py", EXAMPLES / "verl" / "jevlin_tool.py"):
            text = read(path)
            with self.subTest(path=path.name):
                self.assertEqual(call_site_problems(text), [])
                self.assertNotEqual(call_site_problems(text.replace("type(exc).__name__", "str(exc)")), [])
                self.assertNotEqual(call_site_problems(text.replace("type(exc).__name__", "exc.args")), [])
        self.assertNotEqual(call_site_problems("async def f(t):\n    return await t.call('a', {})\n"), [])

    def test_the_mcp_handler_stops_the_process(self) -> None:
        text = read(EXAMPLES / "mcp_server.py")
        calls = [ast.unparse(n.func) for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Call)]
        self.assertIn("os._exit", calls)
        self.assertNotIn("os._exit", [ast.unparse(n.func) for n in ast.walk(ast.parse(text.replace("os._exit(2)", "pass"))) if isinstance(n, ast.Call)])

    def test_a_guard_refusal_marks_the_rollout(self) -> None:
        self.assertIn("self.guard_stopped = True", read(EXAMPLES / "trl_grpo_tools.py"))
        self.assertIn('metrics["jevlin_guard_stop"] = 1.0', read(EXAMPLES / "verl" / "jevlin_tool.py"))

    def test_the_verl_yaml_is_what_the_generator_writes(self) -> None:
        committed = read(EXAMPLES / "verl" / "tool_config.yaml")
        generated = load_generator().generate()
        self.assertEqual(committed, generated)
        self.assertNotEqual(committed.replace('"search"', '"seek"', 1), generated)
        self.assertNotEqual(committed.replace("minLength: 1", "minLength: 2", 1), generated)

    def test_the_verl_yaml_holds_the_tool_layers_schemas(self) -> None:
        generated = load_generator().generate()
        self.assertEqual(len(definitions("openai")), 2)
        for definition in definitions("openai"):
            function: Any = definition["function"]
            for key in ("name", "description"):
                self.assertIn(f"{key}: " + _json(function[key]), generated)
            self.assertIn("required:\n            - " + _json(function["parameters"]["required"][0]), generated)
        for forbidden in FORBIDDEN:
            self.assertNotIn(f"{forbidden}:", generated)

    def test_the_verl_classes_in_the_yaml_exist(self) -> None:
        module_tree = ast.parse(read(EXAMPLES / "verl" / "jevlin_tool.py"))
        classes = {n.name for n in module_tree.body if isinstance(n, ast.ClassDef)}
        for name in re.findall(r"class_name: jevlin_tool\.(\w+)", read(EXAMPLES / "verl" / "tool_config.yaml")):
            self.assertIn(name, classes)


class ExamplesNeverShipTests(unittest.TestCase):
    def test_check_dist_refuses_any_examples_path_and_the_manifest_prunes_it(self) -> None:
        self.assertIn("prune examples", (ROOT / "MANIFEST.in").read_text(encoding="utf-8").splitlines())
        for where, extra in (
            ("wheel", {"examples/openai_tools.py": "x"}),
            ("wheel", {"jevlin/examples/verl/jevlin_tool.py": "x"}),
            ("sdist", {"jevlin-0.1.0/examples/openai_tools.py": "x"}),
            ("sdist", {"jevlin-0.1.0/examples/verl/tool_config.yaml": "x"}),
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
                    self.assertIn("examples/ must not ship", str(cm.exception))


def _json(value: object) -> str:
    return json.dumps(value)


if __name__ == "__main__":
    unittest.main()
