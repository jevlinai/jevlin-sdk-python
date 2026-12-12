# Releasing jevlin

This repository is public, and GitHub deployment environments are available to it. Nothing here publishes without a push of a `v*` tag (PyPI) or a manual run of `release.yml` (TestPyPI). Merging a pull request or pushing a branch publishes nothing. The publish jobs use PyPI Trusted Publishing: there is no token and no secret.

## The maintainer's steps, in order

1. **Turn on private vulnerability reporting** (Settings, Security), which `SECURITY.md` points to.
2. **Create the GitHub environments** `pypi` and `testpypi` in the repository settings, and set their required approvers. These settings are made by the maintainer after the repository is created; no workflow changes them.
3. **Add the pending publishers** on PyPI and on TestPyPI. Each takes: project `jevlin`, owner `jevlinai`, repository `jevlin-sdk-python`, workflow `release.yml`, and environment `pypi` (PyPI) or `testpypi` (TestPyPI).
4. **Run `release.yml` by hand** (`workflow_dispatch`, which publishes to TestPyPI only). Then install from TestPyPI in a fresh virtual environment and run the quickstart with a test key.
5. **Look at the rendered README** on TestPyPI and at the file lists that the `package` job and the `build` job print.
6. **Set the date** of `## [X.Y.Z]` in `CHANGELOG.md` in the release commit, then tag `vX.Y.Z` (the version being released) on `main` and push the tag. The `build` job fails unless the tag is `v` plus `jevlin.__version__`.
7. **Check** https://pypi.org/p/jevlin.

## What the checks do

- `scripts/check_dist.py dist` runs in the `package` job on every pull request and in the `build` job of `release.yml`. It prints every file in the wheel and the sdist, requires the package version and every version inside the artifacts to be equal, and fails on any file outside the allowed lists or any text that looks like a key, a `jevlinai/` repository path other than this project's own, a local path, a test sentinel, or a URL on a host that is not allowed.
- `scripts/check_hygiene.py` runs in the `hygiene` job on every pull request and push to `main`. It reads every committed file and refuses `jevlinai/` repository paths other than this project's own, local paths, email addresses and key shapes. Both scripts share `scripts/_rules.py`. Internal names are checked before code is pushed, not in this repository.

## Before announcing run keys as live

Run these by hand against the deployment that serves run keys, in order:

1. Mint with a `keys:mint` key: a budget of 2 searches and 2 reads, `spend_micros` 20000, expiring in 1 hour, to a `secret_file`.
2. `list()` shows the key without its secret.
3. A pinned search with no `as_of` is served with `filters_applied.as_of.source == "key"`.
4. A pinned read echoes the key's `as_of`.
5. The pinned key on `/v1/run-keys` gets `403 pinned_key_dated_only`.
6. `revoke()` the key; the run key's next search gets `401`.
