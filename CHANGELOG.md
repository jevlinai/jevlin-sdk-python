# Changelog

All notable changes to this package are listed here, in the style of Keep a Changelog.

## [0.2.0] - unreleased

### Run keys and `jevlin.rl`

- Run keys: `client.run_keys.mint`, `list` and `revoke`. A minted key is pinned to a cutoff, with a budget, scopes and an expiry; its secret goes to a new 0600 file (`secret_file=`) or to a `Secret` (`return_secret=True`), and a 201 that does not describe the key asked for, or whose secret cannot be delivered, is revoked with one `DELETE`.
- `Client(pinned_as_of=...)`: a worker client for a run key, which checks every answer against the cutoff it was given.
- `jevlin.rl`: `AccountLimiter` (opt-in spacing per process), `RunBudget` (call and spend caps, as a `Client(gate=...)`) and `RolloutTag`.
- `KeySource.from_file` reads a key of up to 4096 bytes followed by one line ending (`\n` or `\r\n`), as `run_keys.mint` writes it.
- Run keys need API routes that are beta-only today; a later release note will say when they are live.

## [0.1.0] - 2026-12-11

### Added

- `Client.search`: web search through the Jevlin API.
- `Client.fetch`: reads of one to five pages, named by URL or by source id.
- Dated search with a cutoff guard (`as_of`, `DatedGuard`): a request is refused before it is sent unless it is at the cutoff, and a response is refused if it was served at another cutoff or holds a result published after it.
- Typed date evidence (`DateEvidence`) on each citation.
- `Retry-After` handling: a bounded wait per call and in total (`RetryPolicy`), and one retry after a 5xx.
- Key handling from a file or from the environment (`KeySource.from_file`, `KeySource.from_env`); a key is a `Secret` that never appears in `repr`, errors or logs.
- `Client()` with defaults: the base URL is `https://api.jevlin.ai` (`DEFAULT_BASE_URL`) and the key comes from `JEVLIN_API_KEY`.
