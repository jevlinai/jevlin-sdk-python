"""The README and the guides in docs/ against the code: the numbers they state are the code's, and every Python
block compiles, calls the package only with keywords its callables take, reads only attributes its types have, and
holds placeholders, never a key.

Standard library only. A call is checked when the block shows what it calls: a class of the package by name
(`Client(...)`, `DatedGuard(...)`), one of its static or class methods (`KeySource.from_file(...)`), or a method
of a name bound earlier in the same file to such a class (`client = Client()`, `async with AsyncClient() as client`,
`client.run_keys.mint(...)`). A call to one of the package's method names on a name the check cannot place fails,
so a block cannot escape the check by leaving out its setup.

The check follows the package's own annotations from there: a method's return type (`result = client.search(...)`
is a `SearchResult`), a field's type (`result.usage`), and the element type of a tuple field a loop or a
comprehension walks (`for page in result.merged`, `{found.provider for found in page.found_by}`). Every attribute
read on a value of a type it knows must exist on that type.
"""
import ast
import importlib
import inspect
import pathlib
import re
import sys
import textwrap
import types
import typing
import unittest
import urllib.parse
from collections.abc import Callable
from typing import Any

import jevlin.rl
import jevlin.tools
from jevlin import AsyncClient, Client, DatedGuard, FeedbackEvent, KeyBudget, KeySource, Limits, RetryPolicy, Rollouts, Secret, Traces
from jevlin.aio import AsyncLimits, AsyncRollouts, AsyncRunKeys, AsyncTraces
from jevlin.rollouts import MAX_OUTCOME_BYTES
from jevlin.run_keys import RunKeys
from jevlin.transport import MAX_BODY_BYTES, MAX_EXPORT_BYTES
from tests.fakes import FakeTransport, make_client

ROOT = pathlib.Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
GETTING_STARTED = (ROOT / "docs" / "getting-started.md").read_text(encoding="utf-8")
SEARCH = (ROOT / "docs" / "search.md").read_text(encoding="utf-8")
ERRORS_AND_LIMITS = (ROOT / "docs" / "errors-and-limits.md").read_text(encoding="utf-8")
DOC_FILES = (ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md")))
sys.path.insert(0, str(ROOT / "scripts"))
rules: Any = importlib.import_module("_rules")  # the key shapes check_hygiene refuses

# the package's classes a block may call by name, and the methods of their instances
CLASSES: dict[str, type[object]] = {
    "AccountLimiter": jevlin.rl.AccountLimiter,
    "AnswerKeyGuard": jevlin.tools.AnswerKeyGuard,
    "AsyncClient": AsyncClient,
    "AsyncToolSet": jevlin.tools.AsyncToolSet,
    "Client": Client,
    "DatedGuard": DatedGuard,
    "FeedbackEvent": FeedbackEvent,
    "KeyBudget": KeyBudget,
    "KeySource": KeySource,
    "RetryPolicy": RetryPolicy,
    "RolloutTag": jevlin.rl.RolloutTag,
    "RunBudget": jevlin.rl.RunBudget,
    "Secret": Secret,
    "ToolSet": jevlin.tools.ToolSet,
}
# the objects a client's properties return: a property's type is not among a class's annotations
SUB_CLIENTS: dict[str, dict[type[object], type[object]]] = {
    "limits": {Client: Limits, AsyncClient: AsyncLimits},
    "rollouts": {Client: Rollouts, AsyncClient: AsyncRollouts},
    "run_keys": {Client: RunKeys, AsyncClient: AsyncRunKeys},
    "traces": {Client: Traces, AsyncClient: AsyncTraces},
}
# a call to one of these on a name the check cannot place is a failure, not a skip
METHOD_NAMES = frozenset(
    name
    for cls in (*CLASSES.values(), RunKeys, AsyncRunKeys, Rollouts, AsyncRollouts)
    for name, member in vars(cls).items()
    if not name.startswith("_") and (callable(member) or isinstance(member, (staticmethod, classmethod)))
) - {"to_wire", "check_request", "check_response", "before", "after", "slot", "step", "reveal", "rules"}
PLACEHOLDER_HOSTS = frozenset({"example.com", "example.org"})
_BLOCK = re.compile(r"^(?P<indent>[ \t]*)```python[ \t]*\n(?P<body>.*?)^(?P=indent)```[ \t]*$", re.MULTILINE | re.DOTALL)
_FENCED = re.compile(r"^(?P<indent>[ \t]*)```(?P<label>[^\s`]*)[^\n]*\n(?P<body>.*?)^(?P=indent)```[ \t]*$", re.MULTILINE | re.DOTALL)
_URL = re.compile(r"https?://[^\s\"'`)<>]+", re.IGNORECASE)


def _package_class(hint: object) -> type[object] | None:
    """`hint` as a class of this package (`X | None` read as `X`), else None."""
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        rest = [a for a in typing.get_args(hint) if a is not type(None)]
        hint = rest[0] if len(rest) == 1 else None
    if isinstance(hint, type) and hint.__module__.split(".")[0] == "jevlin":
        return hint
    return None


def _hints(obj: object) -> dict[str, Any]:
    """The annotations of a class's fields or a callable's parameters and return, resolved; {} if they cannot be."""
    try:
        return typing.get_type_hints(obj)
    except (NameError, TypeError):
        return {}


def _element(hint: object) -> type[object] | None:
    """The package class a `tuple[X, ...]` holds, else None."""
    args = typing.get_args(hint)
    if typing.get_origin(hint) is tuple and len(args) == 2 and args[1] is Ellipsis:
        return _package_class(args[0])
    return None


def python_blocks(text: str) -> list[tuple[int, str]]:
    """Each ```python block: the line its code starts on, and the code."""
    return [(text.count("\n", 0, m.start("body")) + 1, textwrap.dedent(m.group("body"))) for m in _BLOCK.finditer(text)]


class CallChecker(ast.NodeVisitor):
    """Checks the calls of one file's blocks in order, carrying the names bound to the package's classes from one
    block to the next (a guide's later block may use a client an earlier one built)."""

    def __init__(self) -> None:
        self.env: dict[str, type[object]] = {}
        self.problems: list[str] = []
        self.checked: set[str] = set()
        self.read: set[str] = set()  # `Type.attribute` for each attribute read on a value of a known type
        self.where = ""
        self.first_line = 1

    def check(self, where: str, first_line: int, source: str) -> None:
        self.where, self.first_line = where, first_line
        self.visit(ast.parse(source))

    def _at(self, node: ast.AST) -> str:
        return f"{self.where}:{self.first_line + getattr(node, 'lineno', 1) - 1}"

    def type_of(self, node: ast.expr) -> type[object] | None:
        """The package class `node` evaluates to an instance of, when the block and the annotations show it."""
        if isinstance(node, ast.Name):
            return self.env.get(node.id)
        if isinstance(node, ast.Await):
            return self.type_of(node.value)
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in CLASSES and func.id not in self.env:
                return CLASSES[func.id]
            if not isinstance(func, ast.Attribute):
                return None
            if isinstance(func.value, ast.Name) and func.value.id in CLASSES and func.value.id not in self.env:
                owner: type[object] | None = CLASSES[func.value.id]
            else:
                owner = self.type_of(func.value)
            member = getattr(owner, func.attr, None) if owner is not None else None
            return _package_class(_hints(member).get("return")) if callable(member) else None
        if isinstance(node, ast.Attribute):
            owner = self.type_of(node.value)
            if owner is None:
                return None
            if owner in (Client, AsyncClient) and node.attr in SUB_CLIENTS:
                return SUB_CLIENTS[node.attr][owner]
            return _package_class(_hints(owner).get(node.attr))
        return None

    def element_of(self, node: ast.expr) -> type[object] | None:
        """The package class of what a loop over `node` yields, when `node` is a tuple field of a known type."""
        if isinstance(node, ast.Attribute):
            owner = self.type_of(node.value)
            if owner is not None:
                return _element(_hints(owner).get(node.attr))
        return None

    def bind(self, target: ast.expr, value: type[object] | None) -> None:
        if isinstance(target, ast.Name) and value is not None:
            self.env[target.id] = value
            return
        for name in ast.walk(target):
            if isinstance(name, ast.Name):
                self.env.pop(name.id, None)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        found = self.type_of(node.value)
        for target in node.targets:
            self.bind(target, found)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
            self.bind(node.target, self.type_of(node.value))

    def _visit_with(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self.bind(item.optional_vars, self.type_of(item.context_expr))
        for statement in node.body:
            self.visit(statement)

    def visit_With(self, node: ast.With) -> None:
        self._visit_with(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._visit_with(node)

    def _visit_def(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            if isinstance(arg.annotation, ast.Name) and arg.annotation.id in CLASSES:
                self.env[arg.arg] = CLASSES[arg.annotation.id]
        for statement in node.body:
            self.visit(statement)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_def(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_def(node)

    def _visit_for(self, node: ast.For | ast.AsyncFor) -> None:
        self.visit(node.iter)
        self.bind(node.target, self.element_of(node.iter))
        for statement in (*node.body, *node.orelse):
            self.visit(statement)

    def visit_For(self, node: ast.For) -> None:
        self._visit_for(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._visit_for(node)

    def _visit_comprehension(self, generators: list[ast.comprehension], results: list[ast.expr]) -> None:
        outside = dict(self.env)
        for generator in generators:
            self.visit(generator.iter)
            self.bind(generator.target, self.element_of(generator.iter))
            for condition in generator.ifs:
                self.visit(condition)
        for result in results:
            self.visit(result)
        self.env = outside  # a comprehension's names do not leak

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node.generators, [node.elt])

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node.generators, [node.elt])

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node.generators, [node.elt])

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node.generators, [node.key, node.value])

    def visit_Attribute(self, node: ast.Attribute) -> None:
        owner = self.type_of(node.value)
        if owner is not None:
            if hasattr(owner, node.attr):
                self.read.add(f"{owner.__name__}.{node.attr}")
            else:
                self.problems.append(f"{self._at(node)}: {owner.__name__} has no attribute {node.attr!r}")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        self.check_call(node)
        self.generic_visit(node)

    def check_call(self, node: ast.Call) -> None:
        func = node.func
        label: str
        member: Any
        drop_self = False
        if isinstance(func, ast.Name) and func.id in CLASSES and func.id not in self.env:
            label, member = func.id, CLASSES[func.id]
            if member is Secret:
                self.problems.append(f"{self._at(node)}: a Secret built in a block; show KeySource instead")
                return
        elif isinstance(func, ast.Attribute):
            if isinstance(func.value, ast.Name) and func.value.id in CLASSES and func.value.id not in self.env:
                owner_name = func.value.id
                member = getattr(CLASSES[owner_name], func.attr, None)
            else:
                owner = self.type_of(func.value)
                if owner is None:
                    if func.attr in METHOD_NAMES:
                        self.problems.append(f"{self._at(node)}: cannot tell what `.{func.attr}(...)` is called on")
                    return
                owner_name = owner.__name__
                member = getattr(owner, func.attr, None)
                if member is None:
                    return  # visit_Attribute reports the missing attribute
                drop_self = True
            label = f"{owner_name}.{func.attr}"
            if member is None or not callable(member):
                self.problems.append(f"{self._at(node)}: {label} does not exist or is not callable")
                return
        else:
            return
        self.checked.add(label)
        signature = inspect.signature(member)
        if drop_self:
            signature = signature.replace(parameters=list(signature.parameters.values())[1:])
        if any(k.arg is None for k in node.keywords):
            return  # **mapping: nothing to check by name
        names = [k.arg for k in node.keywords if k.arg is not None]
        if any(isinstance(a, ast.Starred) for a in node.args):
            params = signature.parameters
            takes_any = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
            for name in names:
                p = params.get(name)
                if not takes_any and (p is None or p.kind in (p.POSITIONAL_ONLY, p.VAR_POSITIONAL)):
                    self.problems.append(f"{self._at(node)}: {label}{signature} takes no keyword {name!r}")
            return
        try:
            signature.bind(*([None] * len(node.args)), **dict.fromkeys(names))
        except TypeError as exc:
            self.problems.append(f"{self._at(node)}: {label}{signature}: {exc}")


def check_file(name: str, text: str) -> CallChecker:
    checker = CallChecker()
    for line, source in python_blocks(text):
        checker.check(name, line, source)
    return checker


class ReadmeNumbersTests(unittest.TestCase):
    def test_retry_defaults(self) -> None:
        m = re.search(r"up to (\d+) s for one `Retry-After` and (\d+) s in total per call", ERRORS_AND_LIMITS)
        self.assertIsNotNone(m)
        assert m is not None
        policy = RetryPolicy()
        self.assertEqual((float(m.group(1)), float(m.group(2))), (policy.max_retry_after_s, policy.max_total_wait_s))

    def test_backoff_schedule(self) -> None:
        m = re.search(r"backs off ((?:\d+, )+)then (\d+) s", ERRORS_AND_LIMITS)
        self.assertIsNotNone(m)
        assert m is not None
        stated = [float(x) for x in m.group(1).replace(" ", "").strip(",").split(",")] + [float(m.group(2))]
        policy = RetryPolicy()
        self.assertEqual(stated, [policy.step(n) for n in range(1, 6)])

    def test_timeout_and_body_cap(self) -> None:
        m = re.search(r"Each attempt is cut at `timeout_s` \((\d+) s by default\), from opening the connection to the last byte", ERRORS_AND_LIMITS)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual(float(m.group(1)), float(inspect.signature(Client).parameters["timeout_s"].default))
        m = re.search(r"at most (\d+) MiB", ERRORS_AND_LIMITS)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual(int(m.group(1)) * 1024 * 1024, MAX_BODY_BYTES)
        m = re.search(r"or (\d+) MiB of a rollout export page", ERRORS_AND_LIMITS)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual(int(m.group(1)) * 1024 * 1024, MAX_EXPORT_BYTES)

    def test_how_retry_after_is_used(self) -> None:
        # The floors the guide names are the ones the client applies (test_retry checks the waits)
        self.assertIn("a 429 waits the larger of it and the back-off step", ERRORS_AND_LIMITS)
        self.assertIn("a 5xx the larger of it and `base_wait_s`", ERRORS_AND_LIMITS)
        self.assertIn("`Retry-After: 1` on a first 429 waits 2 s", ERRORS_AND_LIMITS)
        self.assertNotIn("honoured as given", ERRORS_AND_LIMITS)

    def test_macos_trust_roots_are_explained(self) -> None:
        self.assertIn("`Install Certificates.command`", GETTING_STARTED)
        self.assertIn("set `SSL_CERT_FILE` to a CA bundle", GETTING_STARTED)
        self.assertIn("CERTIFICATE_VERIFY_FAILED", GETTING_STARTED)

    def test_the_supported_key_sources_and_the_enforced_rule(self) -> None:
        self.assertIn(
            "The supported ways to get a key are `KeySource.from_file`, `KeySource.from_env` and the default of `Client()`",
            GETTING_STARTED,
        )
        self.assertIn("`Client` takes a `Secret`, never a plain `str`", GETTING_STARTED)
        self.assertNotIn("and nowhere else", GETTING_STARTED)

    def test_page_count_and_python_floor(self) -> None:
        self.assertIn("one to five pages", SEARCH)
        self.assertIn("Python 3.11 or later", README)


class GuideSizeTests(unittest.TestCase):
    """The sizes the rollouts and account guides state are the ones the client applies."""

    def stated(self, guide: str, pattern: str) -> int:
        m = re.search(pattern, (ROOT / "docs" / guide).read_text(encoding="utf-8"))
        assert m is not None, (guide, pattern)
        return int(m.group(1))

    def assert_bound(self, high: int, call: Callable[[int], object]) -> None:
        """`call(high)` gets as far as sending, `call(high + 1)` is refused."""
        with self.assertRaises(AssertionError):  # the fake transport has no answer: the call was sent
            call(high)
        with self.assertRaises(ValueError):
            call(high + 1)

    def test_the_stated_sizes(self) -> None:
        client = make_client(FakeTransport())
        self.assertEqual(self.stated("rollouts.md", r"reads at most (\d+) MiB of an export") * 1024 * 1024, MAX_EXPORT_BYTES)
        self.assertEqual(self.stated("rollouts.md", r"each at most (\d+) KiB") * 1024, MAX_OUTCOME_BYTES)
        managed: dict[str, Any] = {"question_id": "q", "rollout_id": "r", "arm": "a", "as_of": "2026-01-01T00:00:00Z"}
        cases: tuple[tuple[str, str, Callable[[int], object]], ...] = (
            ("rollouts.md", r"`limit` is 1 to (\d+)\. Pass", lambda n: client.rollouts.summary(limit=n)),
            ("rollouts.md", r"An export's `limit` is 1 to (\d+)", lambda n: client.rollouts.export(limit=n)),
            ("rollouts.md", r"at most (\d+) searches and", lambda n: client.rollouts.create_managed(**managed, max_searches=n, max_reads=0)),
            ("rollouts.md", r"searches and (\d+) page reads", lambda n: client.rollouts.create_managed(**managed, max_searches=0, max_reads=n)),
            ("account.md", r"`limit` is 1 to (\d+),", lambda n: client.traces.list(limit=n)),
            ("account.md", r"with 1 to (\d+) events", lambda n: client.feedback("t", [{"type": "judge.agree"}] * n)),
            ("account.md", r"A `trace_id` is 1 to (\d+) of", lambda n: client.traces.get("a" * n)),
        )
        for guide, pattern, call in cases:
            with self.subTest(guide, pattern=pattern):
                self.assert_bound(self.stated(guide, pattern), call)


def with_block_changed(text: str, right: str, wrong: str) -> str:
    """`text` with the first `right` in its first ```python block that holds it replaced by `wrong`."""
    for m in _BLOCK.finditer(text):
        if right in m.group("body"):
            return text[: m.start("body")] + m.group("body").replace(right, wrong, 1) + text[m.end("body") :]
    raise AssertionError(f"no block holds {right!r}")


class DocBlockTests(unittest.TestCase):
    def test_every_python_block_compiles(self) -> None:
        total = 0
        for path in DOC_FILES:
            for line, source in python_blocks(path.read_text(encoding="utf-8")):
                total += 1
                with self.subTest(file=path.name, line=line):
                    try:
                        ast.parse(source)
                    except SyntaxError as exc:
                        self.fail(f"{path.name}:{line + (exc.lineno or 1) - 1}: {exc.msg}")
        self.assertGreaterEqual(len(python_blocks(README)), 2)
        self.assertGreaterEqual(total, 15)

    def test_python_is_fenced_as_python_so_the_checks_see_it(self) -> None:
        for path in DOC_FILES:
            for m in _FENCED.finditer(path.read_text(encoding="utf-8")):
                if m.group("label") == "python":
                    continue
                with self.subTest(file=path.name, fence=m.group("label")):
                    self.assertIn(m.group("label"), {"", "bash", "sh", "json", "text"})
                    self.assertNotRegex(m.group("body"), r"(?m)^\s*(?:from|import)\s|jevlin\.|[A-Za-z_]\(")

    def test_every_keyword_a_block_passes_is_in_the_real_signature(self) -> None:
        checked: set[str] = set()
        for path in DOC_FILES:
            checker = check_file(path.name, path.read_text(encoding="utf-8"))
            checked |= checker.checked
            with self.subTest(file=path.name):
                self.assertEqual(checker.problems, [])
        for label in (
            "Client",
            "Client.search",
            "Client.fetch",
            "RunKeys.mint",
            "AsyncClient",
            "AsyncClient.search",
            "KeySource.from_file",
            "KeyBudget",
            "DatedGuard",
            "AccountLimiter",
            "RunBudget",
            "RunBudget.snapshot",
            "RolloutTag",
            "RolloutTag.for_run_key",
            "ToolSet",
            "ToolSet.definitions",
            "ToolSet.call",
            "AnswerKeyGuard",
            "Client.account",
            "Client.fast_sets",
            "Client.feedback",
            "FeedbackEvent",
            "Traces.list",
            "Traces.get",
            "Limits.get",
            "Limits.set",
            "Rollouts.put_outcome",
            "Rollouts.delete_outcomes",
            "Rollouts.summary",
            "Rollouts.export",
            "Rollouts.create_managed",
        ):
            with self.subTest(checked=label):
                self.assertIn(label, checked)

    def test_a_misspelled_keyword_in_a_readme_block_fails(self) -> None:
        self.assertEqual(check_file("README.md", README).problems, [])
        for right, wrong in (("view=", "veiw="), ("undated=", "undatd="), ("as_of=", "as_off=")):
            with self.subTest(keyword=right):
                problems = check_file("README.md", with_block_changed(README, right, wrong)).problems
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(repr(wrong[:-1]), problems[0])
                self.assertIn("Client.search", problems[0])

    def test_every_attribute_a_block_reads_exists_on_its_type(self) -> None:
        read: set[str] = set()
        for path in DOC_FILES:
            checker = check_file(path.name, path.read_text(encoding="utf-8"))
            read |= checker.read
            with self.subTest(file=path.name):
                self.assertEqual(checker.problems, [])
        for label in (
            "SearchResult.merged",
            "MergedPage.url",
            "MergedPage.found_by",
            "FoundBy.provider",
            "SearchResult.candidates",
            "Candidate.citations",
            "Citation.published",
            "FetchResult.pages",
            "MintResult.info",
            "Account.spend",
            "LimitsState.today",
            "FastSet.name",
            "TracePage.traces",
            "TraceSummary.trace_id",
            "Trace.response",
            "OutcomeStored.stored",
            "OutcomeStored.expires_at",
            "RolloutSummary.totals",
            "RolloutExportPage.lines",
            "ManagedRollout.search_provider",
        ):
            with self.subTest(read=label):
                self.assertIn(label, read)

    def test_a_misspelled_attribute_in_a_readme_block_fails(self) -> None:
        for right, wrong, owner in (
            ("page.found_by", "page.found_bye", "MergedPage"),
            ("found.provider", "found.providers", "FoundBy"),
            ("page.url", "page.uri", "MergedPage"),
            ("citation.published", "citation.publish", "Citation"),
            ("result.merged", "result.merge", "SearchResult"),
        ):
            with self.subTest(change=wrong):
                problems = check_file("README.md", with_block_changed(README, right, wrong)).problems
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f"{owner} has no attribute {wrong.split('.')[-1]!r}", problems[0])

    def test_a_wrong_call_fails_on_every_kind_of_callable(self) -> None:
        cases = (
            ("getting-started.md", "Client(key=", "Client(keys=", "Client"),
            ("search.md", "max_chars=4000", "max_char=4000", "Client.fetch"),
            ("account.md", "limit=20", "limits=20", "Traces.list"),
            ("account.md", "daily_micros=", "day_micros=", "Limits.set"),
            ("rollouts.md", "limit=100)", "limits=100)", "Rollouts.summary"),
            ("rollouts.md", "reward=0.0,", "rewards=0.0,", "Rollouts.put_outcome"),
            ("rollouts.md", 'tool_id="s1",', 'tool="s1",', "Client.search"),
            ("run-keys.md", "secret_file=", "secret_path=", "RunKeys.mint"),
            ("run-keys.md", 'KeySource.from_file("run-7.key")', 'KeySource.from_file("run-7.key", "x")', "KeySource.from_file"),
            ("run-keys.md", 'group_id="step-412")', 'group="step-412")', "RolloutTag"),
            ("dated-search.md", "allowed_providers=", "allowed_provider=", "DatedGuard"),
            ("async.md", "AsyncClient(max_concurrency=", "AsyncClient(concurrency=", "AsyncClient"),
            ("tools.md", "extra=[", "extras=[", "AnswerKeyGuard"),
            ("tools.md", "guard=AnswerKeyGuard()", "answer_key_guard=AnswerKeyGuard()", "ToolSet"),
        )
        for name, right, wrong, label in cases:
            with self.subTest(file=name, change=wrong):
                text = (ROOT / "docs" / name).read_text(encoding="utf-8")
                problems = check_file(name, with_block_changed(text, right, wrong)).problems
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(label, problems[0])

    def test_a_package_method_on_a_name_the_check_cannot_place_fails(self) -> None:
        text = "```python\nresult = c.search(\"example query\", as_of=\"2026-03-01T00:00:00Z\")\n```\n"
        problems = check_file("x.md", text).problems
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("cannot tell", problems[0])

    def test_blocks_hold_placeholders_and_never_a_key(self) -> None:
        for path in DOC_FILES:
            for line, source in python_blocks(path.read_text(encoding="utf-8")):
                with self.subTest(file=path.name, line=line):
                    self.assertFalse(rules.key_shape_hit(source))
                    for url in _URL.findall(source):
                        self.assertIn(urllib.parse.urlsplit(url).hostname, PLACEHOLDER_HOSTS, url)
        # the same checks see a key written into a block
        source = "from jevlin import Client, Secret\nclient = Client(key=Secret(\"" + "sr-" + "abcdef123456\"))\n"
        self.assertTrue(rules.key_shape_hit(source))
        problems = check_file("x.md", "```python\n" + source + "```\n").problems
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("a Secret built in a block", problems[0])


if __name__ == "__main__":
    unittest.main()
