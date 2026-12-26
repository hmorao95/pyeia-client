# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`pyeia-client` is a small, typed Python wrapper around the U.S. Energy Information
Administration (EIA) API v2. It authenticates with an API key, walks the API's
route tree, inspects a dataset's facets/frequencies/columns, and pulls its rows
into tidy pandas DataFrames — paginating past the 5000-row limit — with
CSV/Excel/Parquet/JSON export, incremental updates and a python-fire CLI.

Layout:

- `src/eia_api/`: the package.
  - `__init__.py` re-exports the public names and defines `__version__`.
  - `client.py`: the `EIA` and `AsyncEIA` clients, `RATE_LIMIT` and key
    redaction; the only module that makes HTTP requests.
  - `models.py`: the `Route` record.
  - `query.py`: route paths, `/data` parameters, the checks of `start`, `end`
    and the facet filters, and the sort order.
  - `frames.py`: route and column listings, rows, dates and the tidy shape.
  - `incremental.py`: helpers for `update_csv` and `new_observations`: what
    identifies an observation (period and facets, not a flag, a unit name or a
    description), the frequency of stored rows, and replacing a file.
  - `exceptions.py`: wrapkit's `RateLimitError`, re-exported.
  - `cli.py`: the Fire CLI, `main()` and `cli()`, the console-script entry
    point (`pyeia-client = "eia_api.cli:cli"`).
  - `__main__.py` enables `python -m eia_api`.
  `client` may import the helper modules, never `cli`.
- `tests/`: network-mocked pytest suite (no API calls), one
  `test_<module>.py` per module, the synthetic API in `tests/fakes.py` and
  fixtures in `tests/conftest.py`.
- `outputs/`: default destination for CLI extracts (contents gitignored).

## Setup

Managed with [uv](https://docs.astral.sh/uv/). One command:

```bash
uv sync
```

`.python-version` pins the local environment to Python 3.12, the supported
floor. CI runs the checks there by setting `UV_PYTHON` for the job. Keep that
variable. A `--python` flag on `uv sync` alone does not hold, because the next
`uv run` reads `.python-version` and rebuilds `.venv` on 3.12.

Run anything through `uv run` (the console script lives in `.venv`):

```bash
uv run pyeia-client browse
uv run python -m eia_api --help
```

Live use needs a free API key in the `EIA_API_KEY` environment variable
(register at https://www.eia.gov/opendata/). The test suite does not need one.

## Quality gate (must pass before every commit)

CI runs exactly these; run them locally first:

```bash
uv run ruff check .
uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests         # docstring coverage >= 95%
uv run mypy                                             # strict
uv run pytest                                           # also checks pyproject == CITATION == __version__
```

`uv run pytest` also enforces test coverage >= 92% (`fail_under` in
`[tool.coverage.report]`).

`uvx pre-commit run --all-files` runs the hooks in `.pre-commit-config.yaml`
(install them once with `uvx pre-commit install`). Besides ruff, codespell and
mypy, they validate `pyproject.toml` (validate-pyproject), check that
`uv.lock` matches it (uv-lock) and check the workflows (zizmor, actionlint,
check-github-workflows). mypy runs through `uv run` at the locked version;
every other hook is pinned to a commit SHA. Update them with
`uvx pre-commit autoupdate --freeze`, then set ruff and codespell back to the
versions in `uv.lock` if it moved them past those.

Do not weaken the gate to make it pass. Fix the code, or if a rule is genuinely
wrong for a case, add a narrowly-scoped ignore with a comment explaining why.

## Conventions

- **Docstrings**: verbose Google style: a summary line, an explanatory
  paragraph, then typed `Args:` / `Returns:` / `Raises:`. Every public and most
  private functions are documented; `interrogate` and the ruff `D`/`DOC` rules
  enforce this. Comment non-obvious lines.
- **Typing**: `mypy --strict` must pass; annotate everything. `from __future__
  import annotations` is on.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff
  `EM`). User-facing messages are fine.
- **HTTP**: `EIA` and `AsyncEIA` derive from wrapkit's `BaseClient` and
  `AsyncBaseClient`, which own the session (or httpx client), the User-Agent,
  the timeout, the throttle (`RATE_LIMIT` under the `api.eia.gov` key, one
  budget for both clients), the retries and the masking of the `api_key`
  query parameter. The settings both share are class attributes of
  `_EIABase` (`force_user_agent = False`, so a caller's session keeps its
  own User-Agent; each `__init__` sets `user_agent` to the browser-like
  `_USER_AGENT`). Every request goes through the single `EIA._request` choke
  point, which calls `_send`; the hooks keep the API's behaviour:
  `_resolve_key` falls back to `EIA_API_KEY` for a missing or empty key,
  `_check` accepts every answer and `_decode_json` raises for the API's
  top-level `error` field before the HTTP status, and names the status of an
  answer that is no JSON. Tests mock `_request` (or `session.get`); never hit
  the network in tests.
- **Secrets**: the API key is never logged or written to a file. Keep it that
  way. EIA can repeat it in an answer, so an error never quotes the answer's
  text, and wrapkit masks it in recorded snapshots (0.11.6 or later).
- **No response cache**: the package keeps no copy of API answers on disk;
  every call goes to the API (provider terms restrict storing their content).
  Do not add one back. The only memo is the per-client, in-memory route
  metadata (`_meta_cache`), which saves a metadata request on every
  `get_data` call. Files are written only when the user asks (`to_*`,
  `update_csv`, `--out`).
- **Line length**: formatter targets 88; `E501` allows up to 150.
- **Imports**: fire is imported lazily (inside wrapkit's CLI helpers) on purpose.
- **Shared plumbing**: the HTTP client base classes, logging and redaction, the throttle,
  tidy/polars helpers, incremental updates, writers and Fire helpers come from
  [wrapkit](https://github.com/hmorao95/wrapkit), installed from PyPI within
  the range set in `pyproject.toml`. Fix shared bugs there, release it, then
  update the lock (and the range for a new minor version).

## Tests

- Never hit the network. Feed a synthetic API by monkeypatching `EIA._request`,
  or stub `session.get` with a fake response. See the `client` fixture in
  `tests/conftest.py` and `_fake_request` in `tests/fakes.py`. `conftest.py`
  loads `wrapkit.testing` for a fresh throttle history
  (`wrapkit_fresh_throttles`).
- CLI tests drive fire directly: `fire.Fire(cli, command=[...])`; tests that
  build the default client patch `eia_api.cli.EIA`.
- Add tests for every new behavior; keep coverage healthy.

## Dependencies

- Add runtime deps with `uv add <pkg>`; dev/typing deps go in the `dev`/`typing`
  groups in `pyproject.toml`.
- A dependency used only at runtime by pandas (e.g. `openpyxl`, `pyarrow`) must
  be added to `[tool.deptry.per_rule_ignores] DEP002`, since it is not imported
  directly.

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, EIA's public-domain
terms, credit line and API terms of service are stated, and nothing that EIA's
terms forbid redistributing is committed or shipped in the package.

## Writing for human readers

- Code comments, docstrings, docs, changelog entries, commit messages and PR
  descriptions are read later by someone who was not in the session that
  produced them. Write them for that reader.
- Base public text on the final code and on facts you checked. Lead with the
  behaviour a user sees, or the problem being fixed, then the implementation.
  Spell functions, files and parameters exactly as the code does.
- Leave out discarded approaches, intermediate edits, the tools and local
  commands used, branch or draft status and the session's history, unless the
  reader needs them to follow the change.
- A PR description says what changed and why. It does not list the checks CI
  runs; it does mention what CI cannot show, such as a run against the live
  API or a decision about the source's data terms.
- Keep existing comments that are still useful; change them only when the
  change makes them wrong.
- Before finishing, reread each text you changed as a reader without the
  session's context.

## Code review

- Review thoroughly: report bugs, regressions, missing or weak tests, unclear
  code, needless complexity and departures from this guide.
- Number the findings and order them from most to least severe. Cite the file
  and line for each, and say whether it blocks the merge.
- Review the change itself: leave pre-existing problems in code it does not
  touch out of it, and do not hold human authors to rules meant only for
  agents (committing as the repo owner, for example).

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green. Reference issues with `Closes #N`.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer): after merging to `main`,
  1. move the `[Unreleased]` changelog items under a new `## [X.Y.Z] - <date>`
     section and update the compare links at the bottom;
  2. bump the version in **`pyproject.toml`**, **`src/eia_api/__init__.py`**,
     **`CITATION.cff`**, the README citation line, and **`uv.lock`**
     (`uv lock`);
  3. commit, push, wait for CI;
  4. `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- The package is published to PyPI as `pyeia-client`: a published GitHub release
  triggers `.github/workflows/publish.yml` (uv build + `uv publish` via PyPI
  Trusted Publishing, no token), after checking that the tag,
  `pyproject.toml`, `CITATION.cff` and `__version__` agree. The workflow can
  also be run by hand.
