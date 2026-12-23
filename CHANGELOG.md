# Changelog

All notable changes to this package are listed here, in the style of Keep a Changelog.

## [0.3.0] - 2026-12-24

### Added

- `Client.rollouts` and `AsyncClient.rollouts` (`Rollouts`, `AsyncRollouts`): `put_outcome` and `delete_outcomes`
  (`POST` and `DELETE /v1/rollouts/outcome`), `summary` (`GET /v1/rollouts/summary`, with its `run_key` filter and
  `view="managed"`), `export` (`GET /v1/rollouts/export`, NDJSON read a page at a time), and `create_managed` and
  `delete_managed` (`POST` and `DELETE /v1/rollouts`). Results: `OutcomeStored`, `OutcomesDeleted`,
  `RolloutSummary`, `RolloutExportPage`, `ManagedRollout`. The default transport reads up to 128 MiB of an export page;
  every other answer keeps its 8 MiB cap. `SearchProvider` is exported.
- An export page with no end line, or one that failed before its first whole rollout, is an `UnexpectedResponse`, never
  taken for the last page. An outcome is sent as UTF-8, as its 16 KiB is measured. A `key` field inside a summary's
  `run["key"]`, where a run key's secret would be, is dropped.
- `rollout_handle` and `tool_id` on `search` and `fetch` (sync and async): the `Jevlin-Rollout` and `Jevlin-Tool-Id`
  headers of a managed rollout's calls. A search and a read take both or neither.
- `search_provider` (`"keenable"` or `"perplexity-search"`, optional, not sent when left out) on `create_managed`,
  and `ManagedRollout.search_provider`.
- [Rollouts](docs/rollouts.md) guide.
- `client.traces` (`list`, `get`: `GET /v1/traces` and `/v1/traces/{id}`) and `client.feedback` (`POST /v1/feedback`,
  retried on a 429 only). No date guard covers a trace. Results: `TracePage`, `TraceSummary`, `Trace`; input:
  `FeedbackEvent`, `FeedbackType`.
- `client.account()` (`GET /v1/account`), `client.limits` (`get`, `set`: `GET` and `POST /v1/limits`) and
  `client.fast_sets()` (`GET /v1/fast-sets`). Results: `Account`, `LimitsState`, `FastSets`, `FastSet`.
- All of them on `AsyncClient` too. [Account, limits, traces and feedback](docs/account.md) guide.

### Changed

- Docs: `keenable` is named wherever providers are listed, `balanced` is Exa, Brave, Parallel and Keenable, and run
  keys are described as live.
- Docs: the README says which framework examples have been run against the live service, and the environment's README
  says that `vf-run`'s printed mean counts a rollout the tools stopped as 0.

## [0.2.2] - 2026-12-13

### Added

- `MergedPage.found_by`: the engines that found each merged page, each with its rank (`FoundBy`).

### Changed

- The README is rewritten as a front page, with guides in `docs/`; the package description, keywords and classifiers on PyPI are updated.

### Fixed

- A `DatedGuard` can now be copied (`copy.copy`, `copy.deepcopy`) and pickled; it was an `AttributeError` (#8).
- The cutoff guard now applies a merged entry's own `saved_basis` and `saved_precision`, as it already did for citations and read pages, so a merged entry that 0.2.1 returned can now be refused (#10).
- A merged page dated in a basic or week form (such as `20260227`) was refused when its `date_evidence` was `published_before` or `same_day`, even when the two agreed. It is now judged on the date read: `published_before` needs the latest day the date can be on to be before the cutoff's UTC day, and `same_day` needs the earliest and the latest to be the cutoff's UTC day. Other `published` text that starts with a date is judged the same way. `same_day` passes there only for a date alone, or for a `YYYY-MM-DD` date with an `HH:MM` time or longer and a zone, such as `2026-03-01T10:00Z`; any other text after a date may be on the day before.
- The tool layer now redacts copies of the client's key in page titles, snippets, URLs and read text when their case differs or punctuation splits them, not only exact copies (#12).

## [0.2.1] - 2026-12-12

### Fixed

- The cutoff check now reads every timestamp it compares with one strict format, the same on every supported Python version. On Python 3.14, some unusual timestamp formats were accepted by the cutoff check; they are now refused. If you use Python 3.14, upgrade.
- More date forms are now read by the cutoff check: basic dates, and ISO week dates with or without a day (a week alone counts as its last day).
- A dated answer can now be refused where 0.2.0 accepted it: when a result's `published` starts with a date and continues with text that cannot be read as a time on that day, the guard counts it as on the next day.
- A timestamp with no time zone is now left out by the tool layer's page filter when it falls within 12 hours before the cutoff, since it may have been written in a zone west of UTC.
- A `saved_at` with more than six fraction digits, or with a space instead of `T`, is now refused instead of being read to the microsecond (#11).
- A timed `published` value the check cannot read is now left out on every day, not kept on the cutoff day (#12).

## [0.2.0] - 2026-12-12

### Run keys and `jevlin.rl`

- Run keys: `client.run_keys.mint`, `list` and `revoke`. A minted key is pinned to a cutoff, with a budget, scopes and an expiry; its secret goes to a new 0600 file (`secret_file=`) or to a `Secret` (`return_secret=True`), and a 201 that does not describe the key asked for, or whose secret cannot be delivered, is revoked with one `DELETE`.
- `Client(pinned_as_of=...)`: a worker client for a run key, which checks every answer against the cutoff it was given.
- `jevlin.rl`: `AccountLimiter` (opt-in spacing per process), `RunBudget` (call and spend caps, as a `Client(gate=...)`) and `RolloutTag`.
- `KeySource.from_file` reads a key of up to 4096 bytes followed by one line ending (`\n` or `\r\n`), as `run_keys.mint` writes it.
- Run keys need API routes that are beta-only today; a later release note will say when they are live.

### The tool layer

- `jevlin.AsyncClient`: `search`, `fetch` and `run_keys` (`mint`, `list`, `revoke`) as coroutines, run on the client's own thread pool (`max_concurrency`, 1 to 64, 8 by default), with `Client`'s parameters and defaults. `aclose()` and `async with`. A cancelled call that has started still runs to its end and may still be charged.
- `jevlin.tools`: `ToolSet` (over a `Client`) and `AsyncToolSet` (over an `AsyncClient`) give a model a `search` and a `read` tool, with JSON Schema definitions in the OpenAI, Anthropic and MCP styles and a JSON observation for each call. Dated (a pinned client or `as_of`) or explicitly `live=True`. A tool call never raises for what the model sent; `AuthError`, `SnapshotGuardError`, `ConfigError` and the run budget's caps still raise. A dated search drops, and a dated read withholds, a page timed after the cutoff instant, and a page dated only by a day that starts at or after it.
- `jevlin.tools.AnswerKeyGuard` and `DEFAULT_ANSWER_KEY_RULES`: an opt-in heuristic that leaves benchmark answer sources (Hugging Face datasets, GitHub, Kaggle, Papers with Code) out of search results and refuses to read them, also when wrapped in an archive or redirect URL, behind a translation proxy host, or reached through a redirect on read.

### Dated reads: date evidence, read providers and saved-copy checks

- `use=` (`"training"`, `"evaluation"` or `"serving"`) on `Client.search` and `Client.fetch`, for a dated call only. The guard refuses an answer whose `use` is not the one sent. A service that does not accept the field yet refuses it.
- `FetchedPage` has `saved_at`, `saved_basis`, `saved_precision`, `copy_ref`, `published`, `date_evidence`, `attribution` and `tried`; `Citation` has `saved_at`; `SearchResult` and `FetchResult` have `use`. A provider or reason this package has not seen is passed through unchanged.
- The cutoff guard refuses a copy saved after the cutoff (to the day, when the precision is a day), a `saved_at` it cannot read, and a missing `saved_at` where the copy's basis promises one.
- The copy-date check judges a day-precision `saved_at` by the end of its own calendar day in its own offset, reads `saved_precision` without regard to ASCII case, and treats an unknown precision as a day.
- `FetchedPage.attribution` is a frozen mapping that can be hashed, pickled, copied and passed to `dataclasses.asdict`.

## [0.1.0] - 2026-12-11

### Added

- `Client.search`: web search through the Jevlin API.
- `Client.fetch`: reads of one to five pages, named by URL or by source id.
- Dated search with a cutoff guard (`as_of`, `DatedGuard`): a request is refused before it is sent unless it is at the cutoff, and a response is refused if it was served at another cutoff or holds a result published after it.
- Typed date evidence (`DateEvidence`) on each citation.
- `Retry-After` handling: a bounded wait per call and in total (`RetryPolicy`), and one retry after a 5xx.
- Key handling from a file or from the environment (`KeySource.from_file`, `KeySource.from_env`); a key is a `Secret` that never appears in `repr`, errors or logs.
- `Client()` with defaults: the base URL is `https://api.jevlin.ai` (`DEFAULT_BASE_URL`) and the key comes from `JEVLIN_API_KEY`.
