# Contributing to jevlin

Thank you for helping. This page is the short version; [AGENTS.md](AGENTS.md) has every command CI runs and the
full rules.

## Running the tests

You need Python 3.11 or later and nothing else. From the repository root:

```bash
HTTPS_PROXY=http://127.0.0.1:9 HTTP_PROXY=http://127.0.0.1:9 PYTHONPATH=src python -B -m unittest discover -s tests -t .
python scripts/check_hygiene.py
```

The suite is offline: any test that tries to use the network fails. The type check needs the mypy that
`requirements-dev.txt` pins, in a virtual environment:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/mypy --strict src tests
```

CI runs these, the environment's tests and a build of the package on every pull request.

## The rules in short

- The package uses the standard library only, and supports Python 3.11 and later.
- A key is held only as a `Secret`. It is never printed, logged or put in an exception.
- Date checks fail closed: the cutoff guard refuses rather than guess.
- Files that must not ship stay out of `src/jevlin`.
- Tests, examples and docs use placeholders: invented queries, `example.com` URLs, no real search results and never
  a real key.
- A change to a public signature updates the README or the guide in `docs/` that shows it. `tests/test_docs.py`
  checks every code block in them.

## Opening a pull request

1. Fork the repository and make a branch from `main`.
2. Keep the change to one topic, with tests for what it changes.
3. If users will notice the change, add a line to `CHANGELOG.md`.
4. Run the tests and the hygiene check above, then open the pull request against `main` and say what changed and
   why.

## Reporting a security problem

Please do not open a public issue. Follow [SECURITY.md](SECURITY.md) to report it privately.

## License

The project is under the Apache License 2.0 ([LICENSE](LICENSE)), and a contribution you submit is licensed under
the same terms.
