# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

## [0.9.0] - 2026-12-26

These errors are in 0.8.0. Most are in earlier versions too, but not the unit
code in the tidy shape, the key in snapshots and the refusal of `.xls`. The last
section says which stored files to repair or fetch again.

### Security

- Require wrapkit 0.11.6 (`wrapkit>=0.11.6,<0.12`). EIA can repeat the API key
  in its answers, and wrapkit 0.11.0 to 0.11.2 stored it with them in a recorded
  snapshot (`WRAPKIT_SNAPSHOT=record`). Up to 0.11.5, a key with characters that
  a URL encodes was also shown in that encoded form in log records and in the
  message of an API error, and one with letters outside ASCII stayed in snapshots;
  keys of plain letters and digits, such as EIA's, were masked there. Search older
  snapshots for your key before you share them, or record them again; ask EIA for
  a new key if you have shared one that holds it.

### Fixed

- `update_csv` no longer keeps two rows of one observation when a status flag
  (`dataFlagId`, on the `international` routes), the name of a unit (`unitName`),
  a unit column that is no facet (`units`) or a description
  (`energy-source-desc`) changes. These columns were part of the row key, so a
  figure that arrived was added beside its "not available" row. The fetched row
  now replaces the stored one, in both shapes. What identifies a row is its
  period and its facets, without flags. The unit still tells rows apart where it
  is a facet (the same activity in billion Btu and in million tonnes of carbon
  dioxide), or where two rows of one answer differ in the unit alone. A changed
  text in the tidy `unit` or in a `<column>-units` column is still no revision by
  itself: the row takes it when a figure changes.
  `new_observations(include_revisions=False)` no longer returns a stored
  observation whose flag or unit name changed.
- Value columns of text, such as `county`, `operating-year-month` and
  `prime-source`, are kept as EIA sends them. They came back empty, as every
  value column was turned into numbers. A column with a unit
  (`<column>-units`), or called `value`, is always one of numbers. A column
  without one is text if any of the fetched cells, on all pages, is neither a
  number nor a mark for a missing figure (`NA`, `W`, `--`, `Q`, `(s)`, empty).
  The tidy `value` still holds numbers only, and a warning now names the
  columns of text.
- `update_csv` and `new_observations` raise `ValueError` when the rows are of
  another frequency than the stored ones, and the file is left as it was. An
  update without `frequency` fetches the dataset's default: weekly means
  replaced the Friday prices of a daily file, and in the tidy shape, which dates
  every period by its first day, a yearly figure replaced January's. The
  frequency of a file is told by the form of its periods, the distance between
  its dates and the frequencies that the dataset offers, so a file with one date
  for each series is not checked.
- `new_observations` also returns the rows with a figure in a value column that
  the stored data do not have. They were left out without a word. Stored data
  that hold none of the dataset's value columns, such as keys alone, are compared
  by period and facets, as before.
- `new_observations` no longer reports every row of a plain `pd.read_csv` frame
  as revised on routes with an area called `NA`, which pandas reads as missing.
- `--data generation,gross-generation` on the command line asks for two columns.
  A list with a hyphen in a name was sent as one name, with or without brackets.
- In the tidy shape the facet `unit` of the generator inventory, the code of a
  generating unit, is a dimension, `unit_id`. It was given as the unit of
  measurement of columns without one, such as `latitude`, and was missing from
  the other rows.
- A client that replays a wrapkit snapshot (`WRAPKIT_SNAPSHOT=replay`) needs no
  API key.
- Facet values from a generator are sent with every page. The second page raised
  a `ValueError` about an empty list.
- An answer that is no JSON, such as an HTML error page, is reported with its
  HTTP status, by the status error if it has one. It raised a JSON error that
  named neither the status nor the endpoint.
- The help text and the README no longer offer `.xls`, which is refused.
- `start` and `end` are checked. EIA's own forms are sent as they are; another
  spelling with one reading (`2026/01/15`, `15/01/2026`, `1Q2026`, a date or a
  `Timestamp`) is rewritten, and one with two readings (`01/11/2026`) or none
  raises `ValueError`.
- `to_csv`, `to_excel`, `to_parquet` and `to_json` refuse a `start` after the
  `end`, which replaced an existing file by an empty one.

### Stored files to repair or fetch again

- Files kept with `update_csv` that hold an observation twice: two rows with the
  same `period` (`date` in the tidy shape) and the same facets that differ only
  in `dataFlagId`, `unitName`, `units` or a description. The next `update_csv`
  that covers those periods removes the older row, so one run without `start`
  repairs the file. Until then a warning gives the number of such rows.
- Files with an empty column that should hold text (`county`,
  `operating-year-month`, `operating-company`). One `update_csv` without `start`
  fills it; write the files of `to_csv`, `to_excel`, `to_parquet` and `to_json`
  again.
- Files that were ever updated with another `frequency` than they began with,
  or without it where the dataset's default differs, such as a daily file of
  spot prices. The replaced values look like ordinary ones, so delete such a file
  and fetch it again with its `frequency`.
- Tidy files of the generator inventory: they have no column `unit_id`, and
  codes such as `CC1` as the `unit` of `latitude`. `update_csv` goes on with
  them in their old columns, with a warning; delete the file and fetch it again
  to have the unit codes.
- Your own store filled from `new_observations` after a value column was added
  to the query: the column is empty for the older periods. Compare it once more.

## [0.8.0] - 2026-12-24

### Fixed

- `tidy=True` no longer fails with `ValueError: The column label 'unit' is not
  unique` on routes whose rows carry one `unit` (or `Unit`) column instead of
  a `<measure>-units` column for each measure, such as the Annual and
  International Energy Outlooks. The tidy `unit` is now read from it. Where
  the API also sends the unit's label (`unitName`, on the `international`
  routes) the unit is a facet, and the same observation can come in several
  units: the code is then kept as a dimension, `unit_id`, and `unit` holds the
  label. Tidy frames of other routes and the default shape are unchanged.
- `new_observations` returns an empty frame when the query has no rows, for
  example when nothing newer than `start` is published yet. It raised a
  `KeyError`. `update_csv` already handled this.

### Changed

- `update_csv` runs on wrapkit's shared update, `update_frame`, instead of
  chaining the read, select, merge and write steps itself. What it adds, keeps
  and returns is unchanged, but:
  - the CSV is written through `wrapkit.io.write_frame` rather than
    `DataFrame.to_csv`, so the same extract has the same bytes on every run and
    operating system (`\n` line endings), and the first run's file is sorted by
    the key like later runs' (it used to keep the fetch order);
  - a stored file with other columns (the tidy shape against the default one,
    or a hand-made file missing a column) raises
    `wrapkit.incremental.SchemaChangeError` instead of being merged into a
    mixed file, and the file is left as it was.
- Require wrapkit 0.11 (`wrapkit>=0.11,<0.12`). Nothing changes for users of this package: 0.11 adds a
  shared update engine (`wrapkit.incremental.update_frame`) that a later release may use.
- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".
- Require wrapkit 0.10 (`wrapkit>=0.10,<0.11`). Every answer the client
  receives is now recorded with its time and hashes, and the client can record
  and replay snapshots of the raw answers. Files written through
  `wrapkit.io.write_frame` are now the same bytes on every run and operating
  system (CSV with `\n` line endings).
- Require wrapkit 0.9 (`wrapkit>=0.9,<0.10`).
- Require wrapkit 0.8 (`wrapkit>=0.8,<0.9`).
- `EIA` and `AsyncEIA` are built on wrapkit's `BaseClient` and
  `AsyncBaseClient` (`wrapkit.client`, wrapkit 0.7), which now provide the
  session handling, the User-Agent, the timeout, the throttle (still
  `RATE_LIMIT`, one budget for both clients), the retries and the masking of
  the key in log records and transport errors. The constructors, methods,
  return values, exceptions and their messages, log lines and the CLI are
  unchanged; responses are still never stored on disk. Small differences:
  - `repr()` says whether a key is set and shows the timeout, for example
    `EIA(api_key=set, timeout=60.0)`;
  - the package's browser-like User-Agent is sent with each request instead
    of being set on the session the client makes (whose `headers` now hold
    requests' default); a `session` (or async `client`) passed in that sets
    its own User-Agent keeps it, and its headers are still never modified,
    but one that does not now sends the package's instead of
    `python-requests/...` or `python-httpx/...`;
  - `EIA` can be used as a context manager and has `close()`, which closes a
    session it created; `session` is now a read-only property, and both
    clients gain `user_agent`, `retries` and `base_url` attributes
    (`AsyncEIA` also a `session` property);
  - `AsyncEIA` creates its `httpx.AsyncClient` (which follows redirects)
    with the object instead of on first use, and once closed by `aclose()` or
    `async with` the object cannot send again (it used to open a new client).
- Require wrapkit 0.7 (`wrapkit>=0.7,<0.8`).
- Require wrapkit 0.6 (`wrapkit>=0.6,<0.7`), whose `write_frame`
  refuses Excel output to a `.xls` name instead of writing an `.xlsx`
  workbook under it.

## [0.7.1] - 2026-12-14

### Security

- Requires wrapkit 0.5 (was 0.4.0 or later), which carries wrapkit 0.4.1's
  security fixes. Excel output stored text starting with `=` from the API as a
  live formula, which ran when the file was opened; it is now stored as text.
  A key logged by a child logger reached the console and `--log-file`
  unmasked. An unexpected CLI error printed its traceback, with any key in a
  URL, in clear; it is now masked and exits 1.

## [0.7.0] - 2026-12-12

### Changed

- Code moved to the standard wrapper layout: `core.py` is split into
  `client.py` (`EIA`, `AsyncEIA`, `RATE_LIMIT`), `models.py` (`Route`),
  `query.py` (request parameters), `frames.py` (DataFrames and the tidy shape),
  `incremental.py` (`update_csv` helpers), `exceptions.py` (wrapkit's
  `RateLimitError`) and `cli.py` (the Fire CLI). The console script now
  targets `eia_api.cli:cli`, and `eia_api.__version__` gives the version.
  Public imports from `eia_api` and the `pyeia-client` command are unchanged.
- Maintenance: pre-commit hooks are pinned to commit SHAs and also check
  `pyproject.toml`, `uv.lock` and the GitHub workflows; `.gitattributes`
  (text stored with LF endings), `.editorconfig`, a pull-request template
  and "Writing for human readers" and "Code review" sections in `AGENTS.md`
  are added. The mypy hook now runs through `uv run`, against the project's
  environment. No change to the package.

### Removed

- The `eia_api.core` module, whose code moved to the modules listed
  above. It was never documented; import from `eia_api` instead.

### Security

- GitHub Actions are pinned to commit SHAs, checkouts no longer keep the
  token, workflows get a read-only token by default (the Pages deploy job
  alone can write), and Dependabot waits seven days before proposing a
  new release.

## [0.6.0] - 2026-12-06

### Changed

- No further releases are made under the old name `eia-api`; its last release is 0.5.0. Install `pyeia-client` instead.
- Renamed to `pyeia-client` (was `eia-api`): the PyPI distribution and the repository (and the console command, where it carried the old name). The import package is unchanged.

## [0.5.0] - 2026-12-06

### Removed

- **Breaking:** the on-disk response cache is gone. The package no longer
  keeps copies of EIA answers on disk by itself; files are written only when
  you ask (`to_csv`, `to_excel`, `to_parquet`, `to_json`, `update_csv`, CLI
  `--out`). Removed:
  - the `cache_dir` and `cache_ttl_hours` arguments of `EIA` and `AsyncEIA`
    (passing either now raises `TypeError`), and their `cache_dir` and
    `cache_ttl_seconds` attributes;
  - the `DEFAULT_CACHE_DIR` constant (also from `eia_api.__all__`);
  - the CLI flag `--no-cache`.

  Every call now goes to the API, so a repeated call makes its requests again.
  Those requests still wait on the strict shared throttle (`RATE_LIMIT`, 2
  requests per second). The in-memory route-metadata memo of each client is
  kept, so `get_data` does not repeat the metadata request within one client.
  Old cache folders are no longer read or written: delete `~/.cache/eia_api`
  (or the `cache_dir` you used) by hand.

### Changed

- Published to PyPI as `pyeia-client`; wrapkit now comes from PyPI
  (`wrapkit>=0.4,<0.5`). A published GitHub release publishes the package.
- **Breaking:** Python 3.12 is now the minimum supported version (3.10 reached
  end of life in October 2026); 3.10 and 3.11 users keep the last release that
  supports them (0.4.3). CI runs on 3.12.
- Lock refreshed; soupsieve 4.x (security fixes).
- README: "Data source & license" becomes "Data and terms". It drops the
  wrong "Data ©" wording (EIA data are public domain), says the MIT License
  covers the code only, gives EIA's credit line and links EIA's copyright page
  and API terms of service.
- The client enforces a request limit of 2 requests per second, defined as
  `eia_api.RATE_LIMIT` and described in the README's "Request limits"
  section. EIA publishes no number; it asks programs to throttle and
  suspends keys that do not.
  - The default `requests_per_second` is now `None`, meaning 2 per second
    (was 9 per second).
  - `requests_per_second=None` no longer turns the throttle off; it means
    the limit's rate. A rate above 2 per second raises
    `wrapkit.http.RateLimitError` when the client is built.
  - All clients in a process, sync and async, share one request budget.
- Requests are now retried: 429, 500, 502, 503 and 504 answers and dropped
  connections or timeouts are retried up to four times, each attempt waiting
  on the throttle, and a numeric `Retry-After` is waited out in full (up to
  120 s). The client used to make a single attempt.

### Fixed

- The User-Agent's contact URL now points at this project
  (https://github.com/hmorao95/eia-api) instead of eia.gov.

## [0.4.3] - 2026-11-18

### Fixed

- A `--facets` value the CLI cannot parse (such as `{stateid: [CO, TX}`, a
  missing bracket) no longer ends in a Python traceback. `get_data` now
  raises a `ValueError` when `facets` is not a mapping, and the CLI prints
  it as a one-line error and exits with code 1.
- A bare `--tidy` no longer swallows the next argument. In
  `eia-api update-csv --tidy out.csv electricity/retail-sales ...` the path
  was taken as the value of `--tidy`, so the command failed or wrote the
  wrong shape. Every boolean flag (`--tidy`, `--no-cache`) is now pinned to
  `True` when given bare, wherever it appears.
- A single facet value that is a number, such as `facets={"plantid": 3}` or
  the CLI's `--facets "{stateid: 8}"` (which Fire parses as an int), no
  longer raises `TypeError`. It is sent as one value, like a string.
- `to_excel` no longer cuts hourly timestamps to days. It wrote every `date`
  as a calendar day, so all 24 hours of a day showed the same date. Dates
  are now written as plain days only when every timestamp is at midnight;
  hourly data keeps its time.
- An empty facet list, such as `facets={"stateid": []}`, now raises a
  `ValueError`. It used to drop the filter and fetch every state.
- `update_csv` no longer breaks when the first fetch returns no rows. It
  wrote a CSV holding only a newline, and every later run failed with
  `EmptyDataError`. It now writes nothing in that case, and a blank file left
  by an earlier version is treated like a missing one.
- On Windows, a clone whose path has non-ASCII characters (such as
  `C:\Users\João\...`) left `eia_api` unimportable when `uv sync` built the
  environment on Python 3.10 or 3.11, which read the editable install's `.pth`
  file in the ANSI code page. The development environment now defaults to
  Python 3.12 (`.python-version`), which reads it as UTF-8. CI still runs the
  checks on 3.10. The README gives workarounds for 3.10 and 3.11.

### Security

- wrapkit is now pinned at
  [v0.2.9](https://github.com/hmorao95/wrapkit/releases/tag/v0.2.9) (was
  v0.2.6), which brings these fixes:
  - The API key is now also masked in records from `urllib3.connection`,
    `urllib3.poolmanager` and `httpcore`. urllib3 logs the full request URL,
    key included, at WARNING when a response's headers fail to parse, and
    httpcore logs response headers at DEBUG. Those loggers were not covered,
    so a script or notebook with root log handlers could log the key in clear.
  - Cache entries are written through a temp file created exclusively under a
    random name, owner-only on POSIX. Another account that can write the
    cache directory can no longer redirect the write to another file. An
    entry that is not a regular file is ignored.
  - The CLI's one-line error message is masked by wrapkit too. eia-api
    already masked the key in HTTP errors, so this is a second layer; the
    output is unchanged.
  - Also from v0.2.7 and v0.2.8:
    - `period_start` and `period_end` read more month labels.
    - Incremental keys keep a date's time zone and fractions of a second.
    - The async throttle works under more than one event loop.
    - A failed certificate check is no longer retried.
    - `snake` keeps accented letters. EIA's column names are ASCII, so
      nothing is renamed.

## [0.4.2] - 2026-11-04

### Fixed

- `local-hourly` data no longer crashes `get_data`. Its period labels carry
  a UTC offset (`2024-11-03T01-05`), which the parser that builds the `date`
  column could not handle. These hours are now converted to UTC, so `date`
  stays a plain (timezone-free) UTC timestamp like `hourly` data, and the
  hour repeated when daylight saving time ends gets its own row instead of
  colliding with the first. The `period` column keeps the local label.
- `get_data` no longer repeats or drops rows between pages. It sorted on
  `period` only, so the rows of one period (one per state, sector, ...)
  could come back in a different order on each page. The sort now adds
  `period` and then each facet of the dataset, ascending, after any keys
  you pass, so the order is fixed. This costs one metadata request when
  `data` is given (it is cached). The request parameters change, so pages
  cached by an earlier version are fetched again once.
- `update_csv` and `new_observations` no longer add a second row when EIA
  renames a facet label (such as `stateDescription`, or `stateid_name` in
  the tidy shape). The label was part of the row key, so the renamed row
  looked new. Labels are now compared like values: the stored row is
  updated and reported as revised. Rows a past rename had already doubled
  in a stored CSV are merged into one on the next update, keeping the
  newest label.
- wrapkit is now pinned at v0.2.6 (was v0.2.1), which brings these fixes:
  - Codes such as `"NA"` (Namibia) stay text when the stored CSV is read back;
    they used to turn blank, so those rows were re-added as duplicates.
  - Stored numbers read back exactly, so on pandas before 3.1 unchanged values
    no longer count as revisions and rewrite the file on every run.
  - A zero-byte stored CSV counts as no prior extract.
  - Comparing a column that goes between missing and a value no longer crashes
    the update.
  - A numeric key matches whether it reads `110` or `110.0`, so a revised row
    replaces the stored one instead of being added next to it.
  - A cache entry left half-written by a crash is fetched again instead of
    raising.

### Security

- The API key no longer reaches the disk cache. EIA echoes every request,
  key included, under `request.params`, and the payload was cached as
  received. The key is now dropped before caching. Cache files written by
  earlier versions still hold it: delete `~/.cache/eia_api` (or your
  `cache_dir`) once after upgrading.
- HTTP errors no longer show the API key. The messages of `requests` and
  `httpx` errors quote the request URL, so the CLI's `Error:` line (and any
  traceback) printed the key. They are re-raised with the key masked, without
  the original chained. An `httpx.HTTPStatusError` from `AsyncEIA` now comes
  out as a plain `httpx.HTTPError`.

## [0.4.1] - 2026-11-03

### Changed

- `.gitignore` now also ignores LaTeX build files (`*.aux`, `*.log`,
  `*.synctex.gz`, `*.fdb_latexmk` and the like) and Jupyter checkpoints
  (`.ipynb_checkpoints/`). No change to the package.

## [0.4.0] - 2026-11-03

### Changed

- wrapkit pin moved from v0.1.0 to [v0.2.1](https://github.com/hmorao95/wrapkit/releases/tag/v0.2.1):
  log lines mask registered secrets longest first, so a secret that
  contains another is never masked in pieces. No other change here.
- `pre-commit` is no longer a dev dependency: run the hooks with
  `uvx pre-commit` (for example `uvx pre-commit install`). This drops
  `virtualenv` and `filelock` from `uv.lock`; filelock has no patched release
  for Python 3.10.
- The manual Publish workflow's version check (tag = pyproject = CITATION) now runs
  when the workflow is started from a release tag; it was tied to release events,
  which no longer trigger the workflow.
- The shared plumbing (logging and key redaction, the disk cache and
  `DEFAULT_CACHE_DIR`, the request throttle, the tidy-shape and polars helpers,
  incremental updates, file writers and the CLI's Fire helpers) now comes from
  [wrapkit](https://github.com/hmorao95/wrapkit) v0.1.0, installed from GitHub.
  The public API, outputs and cache files are unchanged. `fire` and `colorlog`
  are now installed through wrapkit.
- The async client's throttle now spaces concurrent requests too (they queue
  for their turn); before, tasks started together could all go at once.

## [0.3.0] - 2026-11-01

### Added

- CLI flag `--no-cache`, accepted before or after any command, to skip the
  on-disk response cache. By default the CLI still caches in
  `~/.cache/eia_api`.
- Opt-in tidy output: `get_data(..., tidy=True)` (sync and async, the `to_*`
  writers, `update_csv`/`new_observations`, and `--tidy` on the CLI's data
  commands) returns exactly `date`, the facet ids as dimensions (plus
  `<facet>_name` labels where the API sends them), `variable` (the measure id),
  `value` (float64) and `unit` (from the `<measure>-units` column, `<NA>` when
  absent), sorted by the dimensions then `date`. The default output is
  unchanged.
- Opt-in polars output: `get_data(..., as_polars=True)` (sync and async) returns
  a `polars.DataFrame`, with `@overload`ed return types. polars is an optional
  extra: `pip install "eia-api[polars]"`.

- Logging: the library now logs to the `eia_api` logger (silent by default via a
  `NullHandler`). Requests, cache hits and expiries, throttle sleeps and each
  page are logged at DEBUG; a summary per fetch, export and incremental update
  at INFO. Both clients log the same lines.
- CLI flags `--log-level` (colored console output on stderr, via `colorlog`) and
  `--log-file` (appends a full DEBUG log with timestamps), accepted with any
  command. On a failed command the traceback goes to the log.
- The API key is masked as `***` in log records from `urllib3` and `httpx`
  (which log full request URLs) and from the package logger.

### Changed

- **Behaviour change:** `cache_dir=None` now disables the on-disk cache (it
  used to mean the default `~/.cache/eia_api` directory); omit the argument or
  pass the new `DEFAULT_CACHE_DIR` for the default. `""` still disables the
  cache, and calling `EIA()` / `AsyncEIA()` with no `cache_dir` caches in
  `~/.cache/eia_api` as before. `DEFAULT_CACHE_DIR` is exported from the
  package; the home directory is looked up when a client is built, not at
  import.
- CI fails when test coverage drops below 92%: `fail_under = 92` in
  `[tool.coverage.report]`, which `uv run pytest` enforces (coverage was
  94.68% when the threshold was set).

### Fixed

- CLI `--facets` codes keep their leading zeros. python-fire reads the mapping as
  a Python literal, so a bare code such as `'{generatorid: 01}'` made it give up
  and pass the whole text on as a string (the command then failed), and
  `'{generatorid: 00}'` became the int `0`. Bare leading-zero codes are now
  read as text; quoted values and other numbers parse as before.
- `update_csv`/`new_observations` compare row keys as text, so numeric-looking
  facet ids (`"01"`, `"3"`) survive the CSV round-trip instead of being treated
  as new rows, and a stored value that is still missing (NaN) no longer counts
  as new on every run.
- CLI period bounds given as bare numbers (`--start 2024`, `--end 202406`) are
  passed to the client as text. python-fire had turned them into ints, which
  broke the `str | None` contract and gave the query a different cache entry
  from the equivalent library call; the query builder now also stringifies the
  bounds.
- `--log-file` no longer gets ANSI color codes in tracebacks on Python 3.13+:
  the file handler re-renders tracebacks instead of reusing the console's
  colored copy.
- The API key is now also masked in `urllib3.util.retry` records, which log the
  full request URL when a connection error is retried or given up on.

- The README, the installation docs and `CITATION.cff` no longer point to PyPI,
  where the package is not published: the PyPI badge and identifier are removed,
  installation uses the GitHub repository, and the citation links to it.

## [0.2.0] - 2026-10-19

### Added

- Documentation site (Sphinx + PyData theme, published to GitHub Pages): install
  and usage guides, an autodoc API reference for `EIA`, `AsyncEIA` and `Route`, a
  glossary, and the changelog. Built and deployed by `.github/workflows/docs.yml`
  (a `docs` dependency group provides Sphinx, the theme and MyST).
- Async client: `AsyncEIA` (also reachable as `EIA.AsyncAPI`), an `httpx`-backed
  counterpart to `EIA` with coroutine versions of `browse`, `metadata`,
  `frequencies`, `facets`, `facet_values`, `data_columns` and `get_data` (same
  pagination, facet encoding, number coercion and parsed `date` column). Works as
  an async context manager and shares the on-disk cache and throttle with the
  sync client, so datasets can be fetched concurrently with `asyncio.gather`.
- Client-side rate limiting: `EIA(requests_per_second=...)` throttles network
  requests (cache hits are never throttled), sleeping just enough between calls
  to stay under the cap. Defaults to a gentle 9/s so bulk pagination stays polite
  to the API; pass `None` to disable.

### Fixed

- `data_columns()` (and therefore `get_data(..., data=None)`) no longer crashes
  on datasets whose metadata maps a column to an empty list instead of an
  `{alias, units}` dict — e.g. the petroleum (`petroleum/pri/*`) and natural-gas
  (`natural-gas/pri/*`) price routes. Such columns are now listed with blank
  alias/units, so a bare `get_data("petroleum/pri/spt")` works.
- `EIA` now actually sends its browser-like User-Agent. The constructor used
  `session.headers.setdefault("User-Agent", ...)`, but a fresh
  `requests.Session` already carries `python-requests/x.y`, so the default was
  never applied and every request went out as `python-requests`. A session the
  client creates now has the header set outright; a caller-supplied `session=` is
  left untouched. `AsyncEIA` was not affected.

## [0.1.0] - 2026-09-13

### Added

- `EIA` client for the U.S. Energy Information Administration (EIA) API v2, with
  the API key read from the constructor or the `EIA_API_KEY` environment
  variable.
- Route-tree browsing: `browse()` (child routes), `metadata()` (raw metadata),
  `frequencies()`, `facets()`, `data_columns()` and `facet_values()`.
- `get_data()` — tidy long DataFrames with automatic pagination past the
  5000-row limit, facet filtering, frequency and inclusive `start`/`end` period
  bounds, numeric coercion of value columns and a parsed `date` column added
  ahead of the API's native `period`.
- Export helpers `to_csv()`, `to_excel()`, `to_parquet()` and `to_json()`, plus
  the matching CLI commands (bare filenames land in the `outputs/` folder).
- Incremental updates: `update_csv()` upserts on the row key (period plus facet
  columns), appending new observations and overwriting values EIA later revises;
  `new_observations()` is the file-free building block returning just the delta.
- On-disk caching of raw JSON responses (24 h TTL, keyed without the API key)
  plus in-process metadata memoisation.
- Command-line interface (`eia-api` / `python -m eia_api`) generated from the
  library with [python-fire](https://github.com/google/python-fire).
- `src/` package layout, `py.typed` marker, and a network-mocked pytest suite.
- Tooling: uv project config, strict ruff lint/format, mypy `--strict`, deptry,
  interrogate (docstring coverage), codespell, pre-commit hooks, and GitHub
  Actions CI and publish workflows.

[Unreleased]: https://github.com/hmorao95/pyeia-client/compare/v0.9.0...HEAD
[0.9.0]: https://github.com/hmorao95/pyeia-client/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/hmorao95/pyeia-client/compare/v0.7.1...v0.8.0
[0.7.1]: https://github.com/hmorao95/pyeia-client/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/hmorao95/pyeia-client/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/hmorao95/pyeia-client/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/hmorao95/pyeia-client/compare/v0.4.3...v0.5.0
[0.4.3]: https://github.com/hmorao95/pyeia-client/compare/v0.4.2...v0.4.3
[0.4.2]: https://github.com/hmorao95/pyeia-client/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/hmorao95/pyeia-client/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/hmorao95/pyeia-client/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/hmorao95/pyeia-client/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/hmorao95/pyeia-client/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/hmorao95/pyeia-client/releases/tag/v0.1.0
