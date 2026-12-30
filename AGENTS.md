# AGENTS.md: the jevlin Python package

How to work in this repository: the commands CI runs, the rules a change must keep, and where things are. It is
written for coding assistants and people alike; [CONTRIBUTING.md](CONTRIBUTING.md) is the short version for people.

## What this is

`jevlin` is the Python client for the Jevlin API: web search across several engines, page reads, and dated search
under a cutoff guard. It is published on PyPI as `jevlin`, runs on Python 3.11 and later, and depends on nothing
outside the standard library. Its user docs are the [README](README.md) and the guides in [docs/](docs/); the API
itself is documented at https://docs.jevlin.ai.

## Commands

CI (`.github/workflows/ci.yml`) runs these on every pull request and every push to `main`. Run them from the
repository root before you push.

Unit tests, on Python 3.11 to 3.15 (Ubuntu) and 3.13 (macOS, Windows). The proxy variables point at a closed port,
so a test that reaches for the network fails:

```bash
HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 PYTHONPATH=src python -B -m unittest discover -s tests -t .
```

The environment's tests (standard library), then a compile of everything:

```bash
HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 PYTHONPATH=src python -B -m unittest discover -s environments/jevlin_dated_search/tests -t environments/jevlin_dated_search
python -m compileall -q src tests environments
```

Type check, with the mypy that `requirements-dev.txt` pins (settings in `pyproject.toml`: strict, Python 3.11):

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/mypy --strict src tests
.venv/bin/mypy --strict --platform win32 src tests
```

Hygiene of every committed file:

```bash
python scripts/check_hygiene.py
```

What ships, with the build tools that `requirements-release.txt` pins:

```bash
python -m pip install -r requirements-release.txt
python -m build
twine check --strict dist/*
python scripts/check_dist.py dist
```

Workflow lint:

```bash
python -m pip install --only-binary ':all:' --require-hashes -r requirements-lint.txt
zizmor --offline .github
```

One test module while you work: `PYTHONPATH=src python -B -m unittest tests.test_guard`.

## Hard rules

A change that breaks one of these is wrong even when every check passes.

1. **Standard library only at runtime.** `dependencies` in `pyproject.toml` stays empty, and nothing under
   `src/jevlin` imports a third-party package. The tests and `scripts/` are standard library too; mypy, build,
   twine and zizmor are tools CI installs, never imports. The examples and the environment pin their own
   frameworks, and neither ships.
2. **Python 3.11 and later.** Use no syntax or library call newer than 3.11. The type check runs as 3.11, and the
   unit tests run on every version from 3.11 to 3.15.
3. **A key is held only as a `Secret`.** It comes from `KeySource` (a mode-0600 file or an environment variable)
   and stays in memory. It is never printed or logged, and never put in a repr, an exception or the environment.
   It is written to a file only when the caller names one (`secret_file` on a run-key mint). Exception text is
   built from a status, a machine code, ids and numbers, never from a server message, a body, a header or a URL
   query (`src/jevlin/errors.py`). `tests/test_secrets.py` checks this with the sentinel key in `tests/fakes.py`.
   A new path that touches a key gets a test there.
4. **Date checks fail closed.** `DatedGuard` checks a dated request before it is sent and a dated response before
   any of it is returned, and refuses (`SnapshotGuardError`) rather than guess. A dated request holds only the
   fields this package builds. A change that lets through something the guard refused needs a test for each side
   and a CHANGELOG line. The rules as they stand are in [docs/dated-search.md](docs/dated-search.md).
5. **Nothing that must not ship goes inside `src/jevlin`.** Every file there ships in the wheel. `check_dist.py`
   refuses a file outside its allowed lists, and text that looks like a key, another `jevlinai/` repository's
   path, a local path, a test sentinel or a URL on a host that is not allowed. A new module is added to `MODULES`
   in `scripts/check_dist.py`; a test keeps that list equal to the modules in `src/jevlin`. Fixtures and test data
   live under `tests/`.
6. **The suite is offline.** `tests/__init__.py` installs a tripwire that makes any connection or name lookup
   raise. Use the fakes in `tests/fakes.py`. The one live check, `tests/test_acceptance.py`, runs only with
   `JEVLIN_ACCEPTANCE=1`, never in CI.
7. **Placeholders only.** Tests, examples and docs use invented queries, `example.com` URLs and no real result or
   page text (`tests/test_content_rule.py`). No real key appears anywhere: `check_hygiene.py` refuses key shapes,
   email addresses, local paths and links to other `jevlinai/` repositories in every committed file.

## Docs

- `tests/test_docs.py` reads every Python block in `README.md` and `docs/*.md`. Each block must compile, call the
  package only with keyword arguments its real signatures take, and hold no key. A change to a public signature
  updates the docs in the same pull request.
- The tests that check the numbers the docs state (retry waits, timeouts, limits) read the guide that states them.
- The README is also the PyPI page, so its links are absolute. It ships, and on GitHub `check_dist.py` allows only
  this repository's page, its issues, and files and folders under
  `https://github.com/jevlinai/jevlin-sdk-python/blob/main/` or `.../tree/main/`. The guides link to each other with
  relative links. Links to the API docs use `https://docs.jevlin.ai/...`.
- Say each thing once: the README answers what the package is and how to start, and each guide owns its topic.

## Layout

- `src/jevlin/`: the package. `client.py` (`Client`), `aio.py` (`AsyncClient`), `run_keys.py`, `rollouts.py` (outcomes, summary, export, managed rollouts), `traces.py` (traces, feedback), `account.py` (account, limits, fast sets), `keys.py`
  (`Secret`, `KeySource`), `guard.py` and `timeutil.py` (the cutoff guard), `evidence.py` (date evidence),
  `types.py` (typed results), `errors.py`, `retry.py`, `transport.py`, `tools.py` (`ToolSet`, `AsyncToolSet`,
  `AnswerKeyGuard`), `rl/` (`AccountLimiter`, `RunBudget`, `RolloutTag`), `_version.py` and `py.typed`.
- `tests/`: the unit tests, the fakes, and `typecheck/`, which mypy checks and nothing runs.
- `docs/`: the guides. They do not ship.
- `examples/`: framework examples on top of `jevlin.tools`. They do not ship; the tests check their structure.
  `examples/audit_answers/` is a scorer for saved answers with tests of its own, which `tests/test_examples.py` runs.
- `environments/jevlin_dated_search/`: an environment of dated questions, its own package with its own tests. It
  does not ship.
- `scripts/`: `check_hygiene.py`, `check_dist.py`, and `_rules.py`, the rules both share.
- `MANIFEST.in` decides what the sdist holds; `tests/test_packaging.py` checks it.

## Changes and releases

- A change a user can notice gets a line in `CHANGELOG.md` (Keep a Changelog).
- The version is in `pyproject.toml` and `src/jevlin/_version.py`; `tests/test_packaging.py` holds both to the
  same number.
- Publishing happens only from a `v*` tag pushed by a maintainer. The steps are in [RELEASING.md](RELEASING.md).
- Security reports go through [SECURITY.md](SECURITY.md), not a public issue.
