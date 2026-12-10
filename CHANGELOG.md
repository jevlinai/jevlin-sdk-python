# Changelog

All notable changes to this package are listed here, in the style of Keep a Changelog.

## [0.1.0] - unreleased

### Added

- `Client.search`: web search through the Jevlin API.
- `Client.fetch`: reads of one to five pages, named by URL or by source id.
- Dated search with a cutoff guard (`as_of`, `DatedGuard`): a request is refused before it is sent unless it is at the cutoff, and a response is refused if it was served at another cutoff or holds a result published after it.
- Typed date evidence (`DateEvidence`) on each citation.
- `Retry-After` handling: a bounded wait per call and in total (`RetryPolicy`), and one retry after a 5xx.
- Key handling from a file or from the environment (`KeySource.from_file`, `KeySource.from_env`); a key is a `Secret` that never appears in `repr`, errors or logs.
- `Client()` with defaults: the base URL is `https://api.jevlin.ai` (`DEFAULT_BASE_URL`) and the key comes from `JEVLIN_API_KEY`.
