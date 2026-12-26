"""
This module provides the client for the U.S. Energy Information Administration (EIA) API v2.

The EIA publishes energy statistics — electricity, petroleum, natural gas, coal,
nuclear, renewables and more — behind a single versioned REST API rooted at
``https://api.eia.gov/v2/``. Unlike a flat "series" API, v2 is organised as a
*tree of routes*: parent routes list child routes, and a leaf dataset exposes a
``/data`` endpoint plus metadata describing its available data columns, facets
(filtering dimensions) and frequencies. Every request carries an ``api_key`` and
the ``/data`` endpoint caps a single response at 5000 rows, so real extracts must
be paginated with ``offset``/``length``.

This module hides all of that behind a small, typed client. Concretely,
:class:`EIA`:

  * authenticates with an API key taken from the constructor or the
    ``EIA_API_KEY`` environment variable,
  * lets you walk the route tree (:meth:`browse`) and inspect a dataset's
    frequencies, facets and data columns (:meth:`metadata`, :meth:`frequencies`,
    :meth:`facets`, :meth:`facet_values`, :meth:`data_columns`),
  * fetches a dataset's rows into a tidy ``pandas`` DataFrame
    (:meth:`get_data`), transparently paginating past the 5000-row limit,
    encoding facet filters, coercing value columns to numbers and adding a parsed
    ``date`` column,
  * exports straight to CSV/Excel/Parquet/JSON (:meth:`to_csv` and friends) and
    keeps a long CSV current with incremental upserts (:meth:`update_csv`,
    :meth:`new_observations`).

Nothing is stored on disk unless asked: every call goes to the API.

This is the only module of the package that makes HTTP requests.

Data source (free API key required):
    https://www.eia.gov/opendata/

Example:
    >>> from eia_api import EIA
    >>> eia = EIA()  # reads EIA_API_KEY from the environment
    >>> eia.browse()  # top-level routes (electricity, petroleum, ...)
    >>> eia.facets("electricity/retail-sales")  # filtering dimensions
    >>> eia.get_data(  # tidy long DataFrame, auto-paginated
    ...     "electricity/retail-sales",
    ...     data="price",
    ...     facets={"stateid": "CO", "sectorid": "RES"},
    ...     frequency="monthly",
    ...     start="2015-01",
    ... )
    >>> eia.to_csv("retail_price.csv", route="electricity/retail-sales", data="price")
"""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For recognising an answer that is no JSON
import os  # For the EIA_API_KEY environment variable
from pathlib import Path  # For the output file paths
from typing import TYPE_CHECKING, Any, ClassVar, Literal, overload  # For type hints

import httpx  # For the async client and its errors
import pandas as pd  # For the DataFrames the client returns
import requests  # For the sync session and its errors
from wrapkit.client import AsyncBaseClient, BaseClient  # For the shared client bases
from wrapkit.http import RateLimit  # For the API's request limit
from wrapkit.incremental import (  # Shared new/revised-row logic.
    read_existing,  # For loading the stored extract
    select_new,  # For picking the new and revised rows
    update_frame,  # For updating a stored CSV in one call
)
from wrapkit.io import write_frame  # For the CSV/Excel/Parquet/JSON writers
from wrapkit.log import package_logger  # For the package logger

from eia_api.frames import (
    _LABEL_COLUMN,  # For the facet label column suffix
    _TIDY_VALUE_COLUMNS,  # For the tidy value columns
    _data_columns_frame,  # For the value-column listing
    _finish,  # For the opt-in output options
    _number_columns,  # For leaving stored text as text
    _parse_period_series,  # For parsing period labels
    _routes_frame,  # For the child-route listing
    _rows_to_frame,  # For turning rows into a DataFrame
)
from eia_api.incremental import (
    _check_frequency,  # For refusing rows of another frequency
    _has_content,  # For spotting an empty stored CSV
    _identity,  # For the columns that identify an observation
    _replacing,  # For replacing a stored CSV whole
    _superseded,  # For the stored rows that a fresh row replaces
    _without_unit_code,  # For tidy files stored without the unit code
)
from eia_api.query import (
    _encode_data_params,  # For encoding the data parameters
    _facet_ids,  # For the facets that the metadata list
    _facet_lists,  # For listing the facet filters once per query
    _listed_ids,  # For the frequencies that the metadata list
    _norm_route,  # For canonical route paths
    _period_bound,  # For the start and end of a query
    _refuse_reversed,  # For a start after the end
    _total_sort,  # For the stable sort keys
)

if TYPE_CHECKING:
    # Imported only for type checking to keep the runtime import graph small;
    # these names are used purely in annotations.
    import logging  # For the logger type
    from collections.abc import Iterable, Mapping, Sequence  # For argument types

    # polars is an optional extra, imported lazily at runtime (``_as_polars``).
    import polars as pl  # For the polars return type
    from wrapkit.incremental import UpdateResult  # For the outcome of an update
    from wrapkit.log import RedactFilter  # For the key redaction filter type


# Root of the versioned API. Every route path is appended to this base, and the
# metadata endpoint for a route is the route itself while its rows live under an
# appended "/data" segment.
_BASE_URL = "https://api.eia.gov/v2/"

# The host every request goes to. It keys the shared throttle, so every client
# in the process (sync and async, all threads) draws on one request budget.
_HOST = "api.eia.gov"

#: The request limit this client enforces. EIA publishes no number: its API
#: documentation only asks programs to throttle their requests per second and
#: per hour, and suspends a key for a while when they do not. Two requests per
#: second is this client's choice. A caller may go slower, never faster.
RATE_LIMIT = RateLimit(
    requests_per_second=2.0,
    source=(
        "no published limit; client default. "
        "https://www.eia.gov/opendata/documentation.php asks programs to "
        "throttle requests per second and per hour (read 2026-12-05)"
    ),
)

# The API refuses to return more than this many rows in a single JSON response,
# so :meth:`EIA.get_data` pages through larger datasets in chunks of this size.
_MAX_LENGTH = 5000

# Environment variable consulted for the API key when one is not passed
# explicitly, so scripts need not hardcode the secret.
_ENV_KEY = "EIA_API_KEY"

# Some EIA endpoints reject requests lacking a browser-like User-Agent, so every
# request sends this one, to avoid being served an error page instead of JSON,
# unless a caller's session or httpx client sets a User-Agent of its own.
_USER_AGENT = (
    "Mozilla/5.0 (compatible; pyeia-client-wrapper/1.0; "
    "+https://github.com/hmorao95/pyeia-client)"
)

# Default per-request timeout in seconds.
_TIMEOUT = 60.0

# The package logger. As a library it only emits records; nothing is printed
# until an application (or the CLI, see ``_configure_logging``) attaches a
# handler, e.g. ``logging.getLogger("eia_api").setLevel("DEBUG")``.
_log = package_logger("eia_api")


def _redacted(exc: Exception, redact: RedactFilter) -> Exception:
    """
    This function copies an HTTP status error with the API key masked in its message.

    The messages of ``requests`` and ``httpx`` errors quote the request URL,
    whose query string carries the key; the CLI prints that message and a
    traceback would show it. Raise the copy ``from None`` so the original
    (and its text) stays out of tracebacks. (wrapkit masks transport errors
    the same way; this covers ``raise_for_status``.)

    Args:
        exc (Exception): A ``requests.RequestException`` or ``httpx.HTTPError``.
        redact (RedactFilter): The client's filter, which knows the key.

    Returns:
        Exception: An error of the same type where it can be rebuilt from a
        message (otherwise ``requests.RequestException`` or
        ``httpx.HTTPError``), with the key masked.
    """
    text = redact.redact(str(exc))
    fallback = (
        httpx.HTTPError
        if isinstance(exc, httpx.HTTPError)
        else requests.RequestException
    )
    try:
        return type(exc)(text)
    except TypeError:  # httpx.HTTPStatusError needs request/response too.
        return fallback(text)


class _EIABase:
    """
    This class holds the settings and hooks the sync and async clients share.

    The class attributes are the settings wrapkit's
    :class:`~wrapkit.client.BaseClient` and
    :class:`~wrapkit.client.AsyncBaseClient` read: the API root, the timeout,
    :data:`RATE_LIMIT` under the ``api.eia.gov`` throttle key (one budget for
    every client, sync and async), the package logger, ``EIA_API_KEY`` and the
    ``api_key`` query parameter, masked in every log record (urllib3 and httpx
    log full URLs) and in transport errors. wrapkit's default request log line
    is the client's own: ``GET <endpoint> <params without the key>``.

    The hooks keep the EIA API's behaviour: the key is read from
    ``EIA_API_KEY`` when none (or an empty one) is given (``_resolve_key``),
    and every answer is read by ``_decode_json``, which surfaces the API's
    top-level ``error`` field before the HTTP status (``_check`` accepts every
    answer).
    """

    distribution: ClassVar[str] = "pyeia-client"
    project_url: ClassVar[str] = "https://github.com/hmorao95/pyeia-client"
    default_base_url: ClassVar[str] = _BASE_URL
    default_timeout: ClassVar[float] = _TIMEOUT
    rate_limit: ClassVar[RateLimit | None] = RATE_LIMIT
    throttle_key: ClassVar[str | None] = _HOST
    logger: ClassVar[logging.Logger] = _log
    error_class: ClassVar[type[Exception]] = RuntimeError
    key_env: ClassVar[str | tuple[str, ...]] = _ENV_KEY
    key_params: ClassVar[tuple[str, ...]] = ("api_key",)
    # Answers are read with the encoding requests or httpx choose, as before.
    response_encoding: ClassVar[str | None] = None
    # A caller's session that sets its own User-Agent keeps it, as before.
    force_user_agent: ClassVar[bool] = False

    # Set by wrapkit's base classes.
    _api_key: str | None
    _redact: ClassVar[RedactFilter]

    @property
    def api_key(self) -> str | None:
        """
        This method returns the EIA API key, or ``None`` when there is none.

        Assigning a key registers it with the redaction filter, so a key set
        after construction is masked too.

        Returns:
            str | None: The key.
        """
        return self._api_key

    @api_key.setter
    def api_key(self, value: str | None) -> None:
        """
        This method sets the key and registers it with the redaction filter.

        Args:
            value (str | None): The new key, or ``None`` for none.
        """
        self._api_key = value
        self._redact.register(value)

    def _resolve_key(self, api_key: str | None) -> str | None:  # ruff: ignore[unused-self] - a wrapkit hook
        """
        This method returns the key to use: the one given, else ``EIA_API_KEY``.

        Unlike wrapkit's default, an empty ``api_key`` also falls back to the
        environment, and the key is used as given (not stripped), as before.
        A missing key is reported by the first call that needs one.

        Args:
            api_key (str | None): The ``api_key`` argument.

        Returns:
            str | None: The key, or ``None`` (or ``""``) for none.
        """
        return api_key or os.environ.get(_ENV_KEY)

    def _check(self, resp: requests.Response | httpx.Response, label: str) -> None:  # ruff: ignore[unused-self] - a wrapkit hook
        """
        This method accepts every answer: ``_decode_json`` reads it.

        EIA reports a bad key or an unknown route in a top-level ``error``
        field, often with a 200 or 403, so the body is read before the status.

        Args:
            resp (requests.Response | httpx.Response): The answer.
            label (str): The endpoint.
        """
        del resp, label

    def _decode_json(
        self, resp: requests.Response | httpx.Response, label: str
    ) -> dict[str, Any]:
        """
        This method returns an answer's ``response`` object, or raises for an error.

        An error page (HTML instead of JSON) is reported by its HTTP status.
        Errors are raised outside the ``except`` blocks, so that the original
        one, which quotes the URL or the page and so perhaps the key, is not
        chained to them.

        Args:
            resp (requests.Response | httpx.Response): The answer.
            label (str): The endpoint.

        Returns:
            dict[str, Any]: The decoded ``response`` object from the payload.

        Raises:
            RuntimeError: If the API returns an ``error`` field.
        """
        error: Exception | None = None
        payload: Any = None
        try:
            payload = resp.json()
        except ValueError as exc:
            error = self._not_json(exc, resp, label)
        # EIA signals a bad key, unknown route, etc. with a top-level "error"
        # (often alongside a 200/403), so surface that before raise_for_status.
        if isinstance(payload, dict) and payload.get("error"):
            msg = f"EIA API error: {payload['error']} (code {payload.get('code')})"
            raise RuntimeError(self._redact.redact(msg))
        try:
            resp.raise_for_status()
        except (requests.RequestException, httpx.HTTPError) as exc:
            # The message quotes the URL, key included; mask it.
            error = _redacted(exc, self._redact)
        if error is not None:
            raise error
        response: dict[str, Any] = payload["response"]
        return response

    def _not_json(
        self, exc: ValueError, resp: requests.Response | httpx.Response, label: str
    ) -> Exception:
        """
        This method says which answer was no JSON, in an error of the same type.

        Args:
            exc (ValueError): What the JSON parser raised.
            resp (requests.Response | httpx.Response): The answer.
            label (str): The endpoint.

        Returns:
            Exception: A JSON error that names the status and the content type,
            without the key.
        """
        kind = resp.headers.get("Content-Type") or "an unknown content type"
        msg = self._redact.redact(
            f"EIA answered {label or 'the top level'} with HTTP {resp.status_code} "
            f"and {kind} instead of JSON"
        )
        # The page is left out: it may quote the key. Bytes that are no text at
        # all raise another ValueError.
        known = (json.JSONDecodeError, requests.exceptions.JSONDecodeError)
        error = type(exc) if isinstance(exc, known) else json.JSONDecodeError
        return error(msg, "", 0)


class EIA(_EIABase, BaseClient):
    """
    This class is a client for browsing and downloading data from the EIA API v2.

    This class is the main entry point of the package. A single instance can
    authenticate, walk the route tree, inspect a dataset's facets and columns,
    and pull its rows into a tidy DataFrame with pagination handled for you.
    Network access and on-disk response caching are managed internally, so most
    callers only ever touch :meth:`browse`, :meth:`facets`, :meth:`facet_values`,
    :meth:`get_data`, the ``to_*`` writers and the incremental helpers.

    Args:
        api_key (str | None): EIA API key. When omitted the ``EIA_API_KEY``
            environment variable is used; if neither is set, calls that hit the
            network raise :class:`ValueError`. Register for a free key at
            https://www.eia.gov/opendata/.
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): Client-side throttle. At most this
            many network requests are issued per second; the client sleeps
            just enough between calls to stay under the cap. ``None`` (the default) means the rate of
            :data:`RATE_LIMIT`, 2 requests per second. A slower rate is allowed;
            a faster one raises :class:`wrapkit.http.RateLimitError`. The
            throttle cannot be turned off, and every client in the process
            shares one budget.
        session (requests.Session | None): Optional pre-configured session, for
            example one already set up to route through a corporate proxy; it
            is never closed by the client. When omitted the client creates
            (and closes) its own. Every request sends the package's
            browser-like User-Agent unless the session sets one of its own;
            a supplied session's headers are never modified.

    The session, the User-Agent, the throttle and the retries come from
    wrapkit's :class:`~wrapkit.client.BaseClient`; use the client as a context
    manager, or call :meth:`close`, to close a session it created.
    """

    # The pair of column families that are *not* part of a row's key: the
    # requested value columns and their paired "<column>-units" strings. Every
    # other column (the period plus the facet columns) forms the natural key used
    # by the incremental helpers to decide which rows are new or revised. Of
    # these, a flag, a unit that is no facet and a description only describe the
    # row (see incremental._identity).
    _UNITS_SUFFIX: ClassVar[str] = "-units"

    # Bound just after :class:`AsyncEIA` is defined (below), so the async client
    # is reachable as ``EIA.AsyncAPI`` for parity with the sync entry point.
    AsyncAPI: ClassVar[type[AsyncEIA]]

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = _TIMEOUT,
        requests_per_second: float | None = None,
        session: requests.Session | None = None,
    ) -> None:
        """
        This method initialises the client and prepares its HTTP session.

        See the class docstring for a description of each argument. The
        constructor performs no network access; it only resolves the API key,
        sets up the HTTP session and throttle (wrapkit's ``BaseClient``) and
        initialises the in-memory metadata memo. A caller's session keeps its
        headers.

        Args:
            api_key (str | None): API key, or ``None`` to read ``EIA_API_KEY``.
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Network-request rate, at most
                that of :data:`RATE_LIMIT`; ``None`` for the limit's rate.
            session (requests.Session | None): Optional pre-built HTTP session,
                used as-is; when ``None`` the client creates its own.
        """
        # The key falls back to the environment (``_resolve_key``); validation
        # is deferred to the first network call so metadata-free use never
        # trips. RATE_LIMIT is a hard ceiling: a faster rate raises
        # RateLimitError here, and ``None`` means the limit's rate.
        super().__init__(
            api_key=api_key,
            timeout=timeout,
            requests_per_second=requests_per_second,
            session=session,
        )
        # The browser-like User-Agent some endpoints insist on.
        self.user_agent = _USER_AGENT

        # In-memory memo of route metadata for the life of this client, so the
        # automatic data-column discovery in ``get_data`` does not repeat the
        # metadata request on every call. Nothing is written to disk.
        self._meta_cache: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    @staticmethod
    def _normalize_route(route: str) -> str:
        """
        This method canonicalises a user-supplied route path.

        Trims surrounding slashes and whitespace and drops a trailing ``/data``
        segment, so ``"/electricity/retail-sales/data/"`` and
        ``"electricity/retail-sales"`` address the same dataset node. The
        ``/data`` and ``/facet`` suffixes are appended by the client, never by
        the caller.

        Args:
            route (str): The route path as supplied by the caller.

        Returns:
            str: The cleaned route with no leading/trailing slash and no trailing
            ``/data`` segment.
        """
        return _norm_route(route)

    def _request(
        self, endpoint: str, params: Sequence[tuple[str, str]]
    ) -> dict[str, Any]:
        """
        This method performs one GET against the API and returns its ``response`` object.

        Every call goes to the API; nothing is stored. EIA reports problems
        as a top-level ``error`` field (e.g. a missing or invalid key) rather
        than always via the HTTP status, so that is checked explicitly and turned
        into a clear exception.
        Transport and HTTP errors are re-raised with the key masked in their
        message, since it quotes the request URL.

        Args:
            endpoint (str): The route path to request, below the base URL and
                already including any ``/data`` or ``/facet/<id>`` suffix.
            params (Sequence[tuple[str, str]]): Request parameters as
                (name, value) pairs. The ``api_key`` pair must be present.

        Returns:
            dict[str, Any]: The decoded ``response`` object from the payload.

        Raises:
            RuntimeError: If the API returns an ``error`` field.
        """  # ruff: ignore[extraneous-docstring-exception] - raised by _decode_json
        # ``_send`` logs the request without the key, waits on the throttle
        # before every attempt, retries 429/5xx answers and transport failures
        # (honouring Retry-After) and masks the key in a transport error. The
        # endpoint, never the URL (it holds the key), names the request.
        resp = self._send("GET", endpoint, params=list(params))
        return self._decode_json(resp, endpoint)

    def _params(self, extra: Iterable[tuple[str, str]] = ()) -> list[tuple[str, str]]:
        """
        This method builds the base parameter list, injecting the (validated) API key.

        A client that replays a snapshot needs no key; wrapkit then gives a
        stand-in, which is never sent.

        Args:
            extra (Iterable[tuple[str, str]]): Additional (name, value) pairs to
                append after the ``api_key`` pair.

        Returns:
            list[tuple[str, str]]: The parameter list starting with the API key.

        Raises:
            ValueError: If no API key was configured.
        """
        if not self.api_key and not self._replaying:
            msg = (
                "No EIA API key configured. Pass api_key=... or set the "
                f"{_ENV_KEY} environment variable. Register for a free key at "
                "https://www.eia.gov/opendata/."
            )
            raise ValueError(msg)
        return [("api_key", self.api_key or self._require_key()), *extra]

    # ------------------------------------------------------------------ #
    # Metadata / browsing
    # ------------------------------------------------------------------ #
    def metadata(self, route: str = "") -> dict[str, Any]:
        """
        This method returns the raw metadata object for a route.

        Requesting a route *without* its ``/data`` endpoint returns metadata: for
        a parent route a list of child ``routes``; for a leaf dataset the
        available ``frequency`` list, ``facets`` list, ``data`` columns and
        ``startPeriod``/``endPeriod``. The result is memoised per process.

        Args:
            route (str): Route path, e.g. ``""`` for the top level or
                ``"electricity/retail-sales"`` for a dataset. Any trailing
                ``/data`` is ignored.

        Returns:
            dict[str, Any]: The decoded metadata ``response`` object.
        """
        route = self._normalize_route(route)
        if route in self._meta_cache:
            return self._meta_cache[route]
        meta = self._request(route, self._params())
        self._meta_cache[route] = meta
        return meta

    def browse(self, route: str = "") -> pd.DataFrame:
        """
        This method lists the child routes beneath a route.

        Use this to walk the API tree from the top level down to a dataset. A
        leaf dataset has no child routes, so an empty frame there is the signal to
        switch to :meth:`data_columns`/:meth:`facets`/:meth:`get_data`.

        Args:
            route (str): Route path to list beneath (``""`` for the top level).

        Returns:
            pd.DataFrame: Columns ``[id, name, description]``, one row per child
            route (empty when the route is a leaf dataset).
        """
        return _routes_frame(self.metadata(route))

    def frequencies(self, route: str) -> pd.DataFrame:
        """
        This method lists the frequencies (periodicities) a dataset supports.

        Args:
            route (str): Dataset route path.

        Returns:
            pd.DataFrame: One row per frequency; columns typically include
            ``[id, description, query, format]`` as provided by the API.
        """
        meta = self.metadata(route)
        return pd.DataFrame(meta.get("frequency", []))

    def facets(self, route: str) -> pd.DataFrame:
        """
        This method lists the facets (filtering dimensions) a dataset exposes.

        Each facet is a dimension such as ``stateid`` or ``sectorid`` whose values
        can be passed to the ``facets`` argument of :meth:`get_data`. Use
        :meth:`facet_values` to enumerate the allowed values of one facet.

        Args:
            route (str): Dataset route path.

        Returns:
            pd.DataFrame: One row per facet; columns typically ``[id,
            description]``.
        """
        meta = self.metadata(route)
        return pd.DataFrame(meta.get("facets", []))

    def data_columns(self, route: str) -> pd.DataFrame:
        """
        This method lists the value columns a dataset offers for the ``data`` argument.

        These are the measured quantities (e.g. ``price``, ``revenue``,
        ``sales``) that :meth:`get_data` requests via ``data[]``. Passing
        ``data=None`` to :meth:`get_data` selects every column listed here.

        Args:
            route (str): Dataset route path.

        Returns:
            pd.DataFrame: Columns ``[id, alias, units]`` (missing pieces blank),
            one row per available value column.
        """
        return _data_columns_frame(self.metadata(route))

    def facet_values(self, route: str, facet_id: str) -> pd.DataFrame:
        """
        This method lists the allowed values of a single facet.

        Args:
            route (str): Dataset route path.
            facet_id (str): The facet whose values to enumerate, e.g.
                ``"stateid"`` (see :meth:`facets`).

        Returns:
            pd.DataFrame: One row per facet value; columns typically ``[id,
            name/alias]`` as provided by the API.
        """
        route = self._normalize_route(route)
        meta = self._request(f"{route}/facet/{facet_id}", self._params())
        return pd.DataFrame(meta.get("facets", []))

    # ------------------------------------------------------------------ #
    # Data
    # ------------------------------------------------------------------ #
    def _resolve_data(self, route: str, data: str | Iterable[str] | None) -> list[str]:
        """
        This method resolves the requested value columns, defaulting to every column.

        A single column may be given as a plain string. ``None`` asks the API
        (via :meth:`data_columns`) for every value column the dataset exposes, so
        ``get_data(route)`` returns all measures without the caller naming them.

        Args:
            route (str): Dataset route path.
            data (str | Iterable[str] | None): One column, several columns, or
                ``None`` for all.

        Returns:
            list[str]: The value-column ids to request.
        """
        if data is None:
            return self.data_columns(route)["id"].tolist()
        if isinstance(data, str):
            return [data]
        return list(data)

    @staticmethod
    def _parse_period(period: pd.Series) -> pd.Series:
        """
        This method parses EIA period labels of any frequency into period-start Timestamps.

        EIA period labels vary by frequency: a bare year (``"2020"``), a month
        (``"2020-03"``), a quarter (``"2020-Q1"``), a date (``"2020-03-15"``) or
        an hour (``"2020-03-15T05"``). Quarters are mapped to their first month;
        ``local-hourly`` labels with a UTC offset (``"2020-03-15T05-05"``) are
        converted to naive UTC; everything else is parsed with pandas'
        mixed-format parser. Labels that do not parse become ``NaT``.

        Args:
            period (pd.Series): The raw ``period`` column returned by the API.

        Returns:
            pd.Series: Period-start Timestamps, with unparseable labels as
            ``NaT``.
        """
        return _parse_period_series(period)

    @overload
    def get_data(
        self,
        route: str,
        data: str | Iterable[str] | None = ...,
        facets: Mapping[str, str | Iterable[str]] | None = ...,
        frequency: str | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        sort: Sequence[tuple[str, str]] | None = ...,
        offset: int = ...,
        length: int = ...,
        max_rows: int | None = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def get_data(
        self,
        route: str,
        data: str | Iterable[str] | None = ...,
        facets: Mapping[str, str | Iterable[str]] | None = ...,
        frequency: str | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        sort: Sequence[tuple[str, str]] | None = ...,
        offset: int = ...,
        length: int = ...,
        max_rows: int | None = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    @overload
    def get_data(
        self,
        route: str,
        data: str | Iterable[str] | None = ...,
        facets: Mapping[str, str | Iterable[str]] | None = ...,
        frequency: str | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        sort: Sequence[tuple[str, str]] | None = ...,
        offset: int = ...,
        length: int = ...,
        max_rows: int | None = ...,
        *,
        tidy: bool = ...,
        as_polars: bool,
    ) -> pd.DataFrame | pl.DataFrame: ...

    def get_data(
        self,
        route: str,
        data: str | Iterable[str] | None = None,
        facets: Mapping[str, str | Iterable[str]] | None = None,
        frequency: str | None = None,
        start: str | None = None,
        end: str | None = None,
        sort: Sequence[tuple[str, str]] | None = None,
        offset: int = 0,
        length: int = _MAX_LENGTH,
        max_rows: int | None = None,
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches a dataset's rows into a tidy DataFrame, paginating as needed.

        Requests the ``/data`` endpoint of ``route`` and follows the API's
        pagination until the whole result (or ``max_rows``) is retrieved, since a
        single response is capped at 5000 rows. The returned frame is tidy — one
        row per observation — with the requested value columns coerced to numbers
        and a parsed ``date`` column added ahead of the raw ``period``.

        Args:
            route (str): Dataset route path, e.g. ``"electricity/retail-sales"``.
                Any trailing ``/data`` is ignored.
            data (str | Iterable[str] | None): Value column(s) to return (see
                :meth:`data_columns`). A single column may be a plain string.
                ``None`` (default) requests every value column the dataset has.
            facets (Mapping[str, str | Iterable[str]] | None): Facet filters as a
                mapping of facet id to one value or several, e.g.
                ``{"stateid": "CO", "sectorid": ["RES", "COM"]}``. Several
                values may also be a set, an array, a column or a generator.
                ``None`` applies no filter (see :meth:`facets`,
                :meth:`facet_values`).
            frequency (str | None): Periodicity to request (e.g. ``"monthly"``,
                ``"annual"``); ``None`` uses the dataset default (see
                :meth:`frequencies`).
            start (str | None): Inclusive lower period bound in the dataset's
                period format (e.g. ``"2015"``, ``"2015-01"``, ``"2015-01-01"``).
                Another spelling with one reading, such as ``"31/01/2015"`` or a
                date object, is rewritten; one with two, such as
                ``"01/02/2015"``, is refused.
            end (str | None): Inclusive upper period bound, same formats.
            sort (Sequence[tuple[str, str]] | None): Sort keys as
                ``(column, direction)`` pairs with direction ``"asc"`` or
                ``"desc"``. Defaults to ``[("period", "asc")]``. ``period`` and
                then each facet id are always appended (ascending) after the
                given keys, so the row order is fixed and paging neither
                repeats nor skips rows.
            offset (int): Row offset to begin at (rarely needed; pagination is
                automatic).
            length (int): Page size per request, capped at 5000.
            max_rows (int | None): Stop after retrieving this many rows. ``None``
                (default) fetches the entire result.
            tidy (bool): Return a standard long shape instead of the default
                one: columns ``date`` (period start), the facet
                ids as dimensions (snake_case, with a facet's label column as
                ``<facet>_name`` where the API sends one), ``variable`` (the
                measure id), ``value`` (float64) and ``unit`` (from the
                ``<measure>-units`` column; ``<NA>`` when absent). One row per
                measure and observation, sorted by the dimensions then ``date``.
            as_polars (bool): Return a ``polars.DataFrame`` (works with
                ``tidy``). Needs the optional ``polars`` extra.

        Returns:
            pd.DataFrame | pl.DataFrame: By default the result as returned by
            the API: columns ``date`` then ``period``, the facet columns, and
            each requested value column with its paired ``<column>-units``
            column (exact set as returned by the API). A value column of
            figures is numeric, and its cells without a figure (``NA``, ``W``,
            ``--``, ``(s)``) are missing. One of text, such as ``county`` or
            ``operating-year-month``, is as sent. Empty when the query
            matches nothing. ``tidy`` and ``as_polars`` change the shape and
            the library as described above.

        Raises:
            ValueError: If ``length`` is not positive, a facet has no values, or
                ``start`` or ``end`` is not a period or has two readings.
        """
        if length <= 0:
            msg = f"length must be a positive integer, got {length}."
            raise ValueError(msg)
        start, end = _period_bound(start, "start"), _period_bound(end, "end")
        # Listed once: a generator would be empty on the second page.
        facets = _facet_lists(facets)

        route = self._normalize_route(route)
        columns = self._resolve_data(route, data)
        # Sort on period then every facet (after any caller keys): rows that tie
        # on the sort keys can come back in a different order on each page,
        # which duplicates or drops rows while paginating.
        sort = _total_sort(sort, self.metadata(route))
        page = min(length, _MAX_LENGTH)

        rows = self._paginate(
            route,
            columns=columns,
            facets=facets,
            frequency=frequency,
            start=start,
            end=end,
            sort=sort,
            offset=offset,
            page=page,
            max_rows=max_rows,
        )
        return _finish(
            self._to_frame(rows, columns),
            columns,
            _facet_ids(self.metadata(route)),
            tidy=tidy,
            as_polars=as_polars,
        )

    def _paginate(
        self,
        route: str,
        *,
        columns: list[str],
        facets: Mapping[str, str | Iterable[str]] | None,
        frequency: str | None,
        start: str | None,
        end: str | None,
        sort: Sequence[tuple[str, str]],
        offset: int,
        page: int,
        max_rows: int | None,
    ) -> list[dict[str, Any]]:
        """
        This method fetches successive pages of a data query and accumulates the rows.

        Loops the ``/data`` endpoint, advancing ``offset`` by the page size until
        a short page arrives, the reported ``total`` is reached, or ``max_rows``
        is collected. See :meth:`get_data` for the argument meanings.

        Args:
            route (str): Normalised dataset route path.
            columns (list[str]): Resolved value-column ids to request.
            facets (Mapping[str, str | Iterable[str]] | None): Facet filters.
            frequency (str | None): Requested periodicity.
            start (str | None): Inclusive lower period bound.
            end (str | None): Inclusive upper period bound.
            sort (Sequence[tuple[str, str]]): Sort keys.
            offset (int): Starting row offset.
            page (int): Page size (already capped at 5000).
            max_rows (int | None): Optional cap on total rows collected.

        Returns:
            list[dict[str, Any]]: The accumulated raw row dictionaries.
        """
        rows: list[dict[str, Any]] = []
        pages = 0
        while True:
            extra = self._data_params(
                columns=columns,
                facets=facets,
                frequency=frequency,
                start=start,
                end=end,
                sort=sort,
                offset=offset,
                length=page,
            )
            resp = self._request(f"{route}/data", self._params(extra))
            batch = resp.get("data", []) or []
            rows.extend(batch)
            pages += 1
            total = resp.get("total")
            _log.debug(
                "%s: page %d, %d rows (%d of %s so far)",
                route,
                pages,
                len(batch),
                len(rows),
                total if total is not None else "?",
            )

            # Stop once we have enough for the caller's cap.
            if max_rows is not None and len(rows) >= max_rows:
                rows = rows[:max_rows]
                break
            # A short page means the server had nothing more to give.
            if len(batch) < page:
                break
            # Otherwise advance; also stop if we have reached the reported total.
            offset += page
            if total is not None and offset >= int(total):
                break
        _log.info("Fetched %d rows from %s in %d page(s)", len(rows), route, pages)
        return rows

    @staticmethod
    def _data_params(
        *,
        columns: list[str],
        facets: Mapping[str, str | Iterable[str]] | None,
        frequency: str | None,
        start: str | None,
        end: str | None,
        sort: Sequence[tuple[str, str]],
        offset: int,
        length: int,
    ) -> list[tuple[str, str]]:
        """
        This method encodes a data query into the API's bracketed query parameters.

        The EIA API expects repeated bracketed keys (``data[]``,
        ``facets[<id>][]``, ``sort[<i>][column]``), which are represented here as
        a list of (name, value) pairs so ``requests`` sends each occurrence.

        Args:
            columns (list[str]): Value-column ids for ``data[]``.
            facets (Mapping[str, str | Iterable[str]] | None): Facet filters.
            frequency (str | None): Requested periodicity.
            start (str | None): Inclusive lower period bound.
            end (str | None): Inclusive upper period bound.
            sort (Sequence[tuple[str, str]]): Sort keys.
            offset (int): Row offset.
            length (int): Page size.

        Returns:
            list[tuple[str, str]]: The encoded query parameters (without the key).
        """
        return _encode_data_params(
            columns=columns,
            facets=facets,
            frequency=frequency,
            start=start,
            end=end,
            sort=sort,
            offset=offset,
            length=length,
        )

    @staticmethod
    def _to_frame(rows: list[dict[str, Any]], columns: list[str]) -> pd.DataFrame:
        """
        This method assembles the tidy DataFrame from accumulated rows.

        Coerces the requested value columns to numbers (the API returns them as
        strings), except those of text, and inserts a parsed ``date`` column
        ahead of the raw ``period``. An empty result yields an empty frame.

        Args:
            rows (list[dict[str, Any]]): Accumulated raw row dictionaries.
            columns (list[str]): The requested value-column ids to coerce.

        Returns:
            pd.DataFrame: The tidy result described in :meth:`get_data`.
        """
        return _rows_to_frame(rows, columns)

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #
    def _rows_to_write(self, kwargs: Mapping[str, Any]) -> pd.DataFrame:
        """
        This method fetches the rows of a file writer.

        A ``start`` after the ``end`` is refused first: it gives no rows, and
        an empty file would take the place of a good one.

        Args:
            kwargs (Mapping[str, Any]): The arguments for :meth:`get_data`.

        Returns:
            pd.DataFrame: The rows.
        """
        _refuse_reversed(kwargs.get("start"), kwargs.get("end"))
        frame: pd.DataFrame = self.get_data(**kwargs)
        return frame

    def to_csv(self, path: str | Path, **kwargs: Any) -> Path:
        """
        This method fetches data and writes it to a CSV file in one step.

        A thin convenience wrapper around :meth:`get_data` that forwards its
        keyword arguments and persists the tidy result.

        Args:
            path (str | Path): Destination CSV path.
            **kwargs (Any): Forwarded verbatim to :meth:`get_data` (``route``,
                ``data``, ``facets``, ``frequency``, ``start``, ``end``, ``tidy``, ...).

        Returns:
            Path: The path that was written.
        """
        frame = self._rows_to_write(kwargs)
        path = write_frame(frame, path, "csv")
        _log.info("Wrote %d rows to %s", len(frame), path)
        return path

    def to_excel(self, path: str | Path, **kwargs: Any) -> Path:
        """
        This method fetches data and writes it to an Excel (.xlsx) workbook in one step.

        The Excel counterpart of :meth:`to_csv`, using the bundled ``openpyxl``
        engine. A parsed ``date`` column that holds only midnights (daily and
        coarser data) is written as plain calendar days so Excel does not show
        a spurious midnight time component; hourly timestamps keep their time.

        Args:
            path (str | Path): Destination ``.xlsx`` path.
            **kwargs (Any): Forwarded verbatim to :meth:`get_data` (including
                ``tidy=True``).

        Returns:
            Path: The path that was written.
        """
        frame = self._rows_to_write(kwargs).copy()
        path = Path(path)
        # Excel renders a datetime cell with a time component; convert the parsed
        # dates to plain ``date`` objects so Excel shows just the day.
        # Only when every timestamp is at midnight: hourly data keeps its time.
        if "date" in frame.columns:
            dates = pd.to_datetime(frame["date"])
            if (dates.dropna() == dates.dropna().dt.normalize()).all():
                frame["date"] = dates.dt.date
        write_frame(frame, path, "excel")
        _log.info("Wrote %d rows to %s", len(frame), path)
        return path

    def to_parquet(self, path: str | Path, **kwargs: Any) -> Path:
        """
        This method fetches data and writes it to a Parquet file in one step.

        The Parquet counterpart of :meth:`to_csv`, using the bundled ``pyarrow``
        engine. Handy for dropping extracts straight into a data pipeline.

        Args:
            path (str | Path): Destination ``.parquet`` path.
            **kwargs (Any): Forwarded verbatim to :meth:`get_data` (including
                ``tidy=True``).

        Returns:
            Path: The path that was written.
        """
        frame = self._rows_to_write(kwargs)
        path = write_frame(frame, path, "parquet")
        _log.info("Wrote %d rows to %s", len(frame), path)
        return path

    def to_json(self, path: str | Path, **kwargs: Any) -> Path:
        """
        This method fetches data and writes it to a JSON file in one step.

        Writes a list of record objects (one per row), with dates in ISO format.

        Args:
            path (str | Path): Destination ``.json`` path.
            **kwargs (Any): Forwarded verbatim to :meth:`get_data` (including
                ``tidy=True``).

        Returns:
            Path: The path that was written.
        """
        frame = self._rows_to_write(kwargs)
        path = write_frame(frame, path, "json")
        _log.info("Wrote %d rows to %s", len(frame), path)
        return path

    # ------------------------------------------------------------------ #
    # Incremental update
    # ------------------------------------------------------------------ #
    @classmethod
    def _key_columns(cls, frame: pd.DataFrame, value_cols: Iterable[str]) -> list[str]:
        """
        This method returns the columns that identify a row (period plus facet columns).

        A row's identity is everything that is not a measured value: the parsed
        ``date`` is derived from ``period`` and so is excluded, as are the
        requested value columns and their ``<column>-units`` companions.

        Args:
            frame (pd.DataFrame): A fetched (or stored) long frame.
            value_cols (Iterable[str]): The requested value-column ids.

        Returns:
            list[str]: The identifying (key) columns present in ``frame``.
        """
        values = set(value_cols)
        return [
            c
            for c in frame.columns
            if c != "date" and c not in values and not c.endswith(cls._UNITS_SUFFIX)
        ]

    @classmethod
    def _row_key(
        cls, frame: pd.DataFrame, value_cols: list[str], *, tidy: bool
    ) -> tuple[list[str], list[str], list[str]]:
        """
        This method returns a frame's key columns, compared values and facet label columns.

        In the default shape the key is ``period`` plus the facet columns and the
        compared values are the requested measures. In the tidy shape there is no
        ``period``, so ``date`` joins the key (dimensions plus ``variable`` plus
        ``date``) and the only compared value is ``value``.

        A facet's label (``stateDescription`` after ``stateid``; ``stateid_name``
        in the tidy shape) is left out of the key and returned on its own, to be
        compared like a value: EIA renames labels now and then, and a label in
        the key turned the renamed row into a second copy of the stored one.

        Args:
            frame (pd.DataFrame): A fetched frame in either shape.
            value_cols (list[str]): The requested value-column ids.
            tidy (bool): Whether ``frame`` is in the tidy shape.

        Returns:
            tuple[list[str], list[str], list[str]]: The key columns, the
            (numeric) value columns and the label columns.
        """
        if tidy:
            keys = [c for c in frame.columns if c not in _TIDY_VALUE_COLUMNS]
            values = ["value"]
        else:
            keys, values = cls._key_columns(frame, value_cols), value_cols
        labels: list[str] = []
        prev: str | None = None
        for col in keys:
            # A label directly follows the id it names (see _dimension_map).
            if prev is not None and (
                col == f"{prev}_name" if tidy else bool(_LABEL_COLUMN.search(col))
            ):
                labels.append(col)
                prev = None
            else:
                prev = None if col == "period" else col
        return [c for c in keys if c not in labels], values, labels

    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        route: str,
        data: str | Iterable[str] | None = None,
        *,
        include_revisions: bool = True,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        This method fetches only the observations missing from an already-extracted set.

        Given what has already been pulled (an in-memory long DataFrame or a path
        to a long CSV), this fetches the latest data and returns only the rows not
        already held: newer periods for tracked facet combinations, every row of
        combinations never extracted, and the rows with a figure in a value column
        that the stored data do not have. (Stored data that hold none of the
        route's value columns, such as keys alone, are compared by their keys.)
        With ``include_revisions`` (the default) it also returns values EIA has
        since revised. Rows of another frequency than the stored ones are refused,
        as in :meth:`update_csv`.

        This is the file-free building block behind :meth:`update_csv`; reach for
        it when the delta should be returned in memory to append to a custom store
        (a database, a different file format, and so on). Pass ``tidy=True`` when
        ``existing`` is in the tidy shape.

        Args:
            existing (pd.DataFrame | str | Path): The prior extract, as a long
                DataFrame or a path to a long CSV. The path is the safer choice:
                a plain ``pd.read_csv`` turns codes such as ``01`` into numbers
                and the text ``NA`` into a missing value.
            route (str): Dataset route path.
            data (str | Iterable[str] | None): Value column(s) to fetch (see
                :meth:`get_data`).
            include_revisions (bool): Also include values EIA has revised, not
                just entirely new observations.
            **kwargs (Any): Further filters forwarded to :meth:`get_data`
                (``facets``, ``frequency``, ``start``, ``end``, ``tidy``, ...).

        Returns:
            pd.DataFrame: A long DataFrame of just the missing (and optionally
            revised) rows; empty when ``existing`` is already up to date.
        """
        value_cols = self._resolve_data(route, data)
        fresh: pd.DataFrame = self.get_data(
            route, data=value_cols, as_polars=False, **kwargs
        )
        if fresh.empty:
            # No rows in the answer (nothing published in the range yet), so no
            # columns to compare on either.
            _log.info("%s: no rows fetched", route)
            return fresh
        tidy = bool(kwargs.get("tidy"))
        # Only the numeric values are parsed back; labels stay text.
        numbers = _number_columns(fresh, ["value"] if tidy else value_cols)
        stored = read_existing(existing, fresh, numbers, text_cols=["period"])
        if tidy:
            fresh = _without_unit_code(fresh, stored)
        key_cols, compare_cols, label_cols = self._row_key(fresh, value_cols, tidy=tidy)
        facet_ids = _facet_ids(self.metadata(route))
        identity = _identity(fresh, key_cols, facet_ids, tidy=tidy)
        self._refuse_other_frequency(
            stored, fresh, identity, route, kwargs, "The stored data"
        )
        # A measure that was added to the query is missing from every stored
        # row. (Stored rows without any of the route's measures, such as keys
        # alone or figures under a name of the caller's own, show no such gap:
        # only new keys count.)
        added: list[str] = []
        if {*compare_cols, *self.data_columns(route)["id"]} & set(stored.columns):
            added = [c for c in compare_cols if c not in stored.columns]
        prior = stored.assign(**dict.fromkeys(added, float("nan")))
        probe = fresh.assign(_row=range(len(fresh)))
        for col in (*key_cols, *label_cols):
            # pandas reads the text "NA", EIA's name for some areas, as missing.
            if col in prior.columns and not (prior[col] == "NA").any():
                probe[col] = probe[col].mask(probe[col] == "NA")
        # Without revisions, a stored observation counts as held whatever its
        # flag or unit, and only a figure in an added measure is new.
        picked = select_new(
            probe,
            prior,
            key_cols if include_revisions else identity,
            [*compare_cols, *label_cols] if include_revisions else added,
        )
        new = fresh.iloc[picked["_row"].tolist()].reset_index(drop=True)
        _log.info(
            "%s: %d new/revised rows versus the existing extract", route, len(new)
        )
        return new

    def _refuse_other_frequency(
        self,
        stored: pd.DataFrame,
        fresh: pd.DataFrame,
        identity: list[str],
        route: str,
        kwargs: Mapping[str, Any],
        holder: str,
    ) -> None:
        """
        This method refuses fetched rows of another frequency than the stored ones.

        See :func:`eia_api.incremental._check_frequency`. A query without a
        ``frequency`` gets the default that the route's metadata name.

        Args:
            stored (pd.DataFrame): The stored rows.
            fresh (pd.DataFrame): The fetched rows.
            identity (list[str]): The columns that identify an observation.
            route (str): Dataset route path.
            kwargs (Mapping[str, Any]): The arguments for :meth:`get_data`.
            holder (str): What holds the stored rows, for the message.
        """
        meta = self.metadata(route)
        asked = kwargs.get("frequency") or meta.get("defaultFrequency")
        offered = _listed_ids(meta, "frequency")
        _check_frequency(stored, fresh, identity, asked, offered, holder)

    def update_csv(
        self,
        path: str | Path,
        route: str,
        data: str | Iterable[str] | None = None,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        This method incrementally updates a long-format CSV with new and revised rows.

        On the first run (the file does not yet exist) this writes the full
        extract. On later runs it reads what was already saved, fetches the latest
        data, and upserts on the row key (period plus facet columns; in the tidy
        shape the dimensions, ``variable`` and ``date``) — appending new
        observations and overwriting any values EIA has since revised, while
        keeping stored history the fresh pull no longer covers. Re-running it
        keeps recently published periods correct rather than frozen at their
        first, preliminary value. If nothing changed, or the fetch returned no
        rows, the file is left untouched (and not created on a first run). The
        update is wrapkit's ``update_frame``, so the file is sorted by the key
        and has the same bytes on every run. Use the same ``tidy`` setting on
        every run: a stored file of another shape raises
        ``wrapkit.incremental.SchemaChangeError``.

        A status flag (``dataFlagId``), a unit that is no facet of the route and
        a description are not part of an observation's identity: when one of
        them changes, the fetched row takes the place of the stored one. A file
        that holds both, written by version 0.8.0 or earlier, loses the older
        row when an update covers the period.

        Use the same ``frequency`` on every run too. Leaving it out means the
        dataset's default, not the file's: weekly means would replace the
        Friday prices of a daily file. Such an update raises ``ValueError`` and
        leaves the file alone.

        Args:
            path (str | Path): Long-format CSV to create or update in place.
            route (str): Dataset route path.
            data (str | Iterable[str] | None): Value column(s) to fetch (see
                :meth:`get_data`).
            **kwargs (Any): Further filters forwarded to :meth:`get_data`
                (``facets``, ``frequency``, ``start``, ``end``, ``tidy``, ...).

        Returns:
            pd.DataFrame: The rows that were newly added or revised; empty when
            the file was already up to date.
        """
        path = Path(path)
        tidy = bool(kwargs.get("tidy"))
        value_cols = self._resolve_data(route, data)
        fresh: pd.DataFrame = self.get_data(
            route, data=value_cols, as_polars=False, **kwargs
        )

        if fresh.empty:
            # Nothing fetched: nothing to add, and on a first run writing it
            # would leave a CSV without rows.
            if _has_content(path):
                _log.info("%s is already up to date", path)
            else:
                _log.info("No data fetched; %s not written", path)
            return fresh
        if path.exists() and not _has_content(path):
            # A blank file (the lone newline earlier versions wrote for an
            # empty first fetch) holds no extract; wrapkit reads a zero-byte
            # file as a first run.
            path.write_bytes(b"")

        # The stored rows as text.
        stored = read_existing(path, fresh, text_cols=["period"])
        in_columns = _without_unit_code(fresh, stored) if tidy else fresh
        recoded = len(in_columns.columns) < len(fresh.columns)
        fresh = in_columns
        key_cols, compare_cols, label_cols = self._row_key(fresh, value_cols, tidy=tidy)
        if recoded:
            # Such a file has the code as the unit of measures without one.
            label_cols.append("unit")
            _log.warning(
                "%s was written without the unit codes (unit_id); it goes on without "
                "them. Fetch it again into a new file to have them",
                path,
            )
        facet_ids = _facet_ids(self.metadata(route))
        identity = _identity(fresh, key_cols, facet_ids, tidy=tidy)
        self._refuse_other_frequency(stored, fresh, identity, route, kwargs, str(path))
        # wrapkit's update_frame reads the stored rows (parsing only the
        # numeric values back; text, labels and ``period`` stay text), picks the
        # new and revised rows, upserts them (the fresh row wins wherever a key
        # collides, stored history absent from ``fresh`` is kept) and writes
        # the file with the same bytes on every run. The default shape sorts
        # by its key (period first); the tidy shape by its dimensions, then
        # date.
        sort_cols = (
            [*(c for c in key_cols if c != "date"), "date"] if tidy else key_cols
        )

        def update(target: Path) -> UpdateResult:
            """
            This function merges the fetched rows into a file.

            Args:
                target (Path): The stored file, or the draft of its replacement.

            Returns:
                UpdateResult: What wrapkit's ``update_frame`` reports.
            """
            return update_frame(
                target,
                fresh,
                key_cols,
                sort_cols,
                value_cols=[*compare_cols, *label_cols],
                number_cols=_number_columns(fresh, compare_cols, stored),
                text_cols=["period"],
            )

        replaced = _superseded(stored, fresh, key_cols, identity)
        if replaced.any():
            # update_frame would add the fetched rows beside these.
            with _replacing(path) as draft:
                stored[~replaced].to_csv(
                    draft, index=False, lineterminator="\n", encoding="utf-8"
                )
                result = update(draft)
            _log.info(
                "Replaced %d stored rows of %s whose flag, unit or description changed",
                int(replaced.sum()),
                path,
            )
        else:
            result = update(path)
        self._log_repeated(path, stored[~replaced], key_cols, identity)
        if result.created:
            _log.info("Created %s with %d rows", path, result.rows)
        elif not result.written:
            _log.info("%s is already up to date", path)
        else:
            _log.info(
                "Upserted %d new/revised rows into %s (%d rows total)",
                len(result.changes),
                path,
                result.rows,
            )
        return result.changes

    @staticmethod
    def _log_repeated(
        path: Path, kept: pd.DataFrame, key_cols: list[str], identity: list[str]
    ) -> None:
        """
        This method warns of observations that a file still holds more than once.

        Args:
            path (Path): The stored file.
            kept (pd.DataFrame): The stored rows that the update did not cover
                or that it left as they were.
            key_cols (list[str]): The columns of the row key.
            identity (list[str]): Those that identify an observation.
        """
        if identity == key_cols or not set(identity) <= set(kept.columns):
            return
        repeated = int(kept.duplicated(identity).sum())
        if repeated:
            _log.warning(
                "%s holds %d rows of an observation that it also holds with another "
                "flag, unit or description; an update that covers their periods (run "
                "it without start) keeps the current row of each",
                path,
                repeated,
            )


class AsyncEIA(_EIABase, AsyncBaseClient):
    """
    This class is the async counterpart of :class:`EIA`, backed by ``httpx.AsyncClient``.

    Mirrors the read surface of :class:`EIA` — route browsing, metadata
    inspection and :meth:`get_data` (with the same automatic pagination, facet
    encoding, number coercion and parsed ``date`` column) — but every network
    method is a coroutine, so many datasets can be fetched concurrently with
    ``asyncio.gather``. Client-side throttling behaves exactly as in the sync
    client, and the two share one request budget.

    Use it as an async context manager so the underlying HTTP client is closed
    cleanly (or call :meth:`aclose` yourself)::

        async with AsyncEIA() as eia:
            monthly, retail = await asyncio.gather(
                eia.get_data("natural-gas/pri/fut", frequency="monthly"),
                eia.get_data("electricity/retail-sales", data="price"),
            )

    It is also reachable as :attr:`EIA.AsyncAPI` for parity with the sync client.

    Args:
        api_key (str | None): EIA API key; falls back to ``EIA_API_KEY``.
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): Network-request rate, at most that
            of :data:`RATE_LIMIT`; ``None`` (the default) for the limit's rate.
            A faster rate raises :class:`wrapkit.http.RateLimitError`.
        client (httpx.AsyncClient | None): Optional pre-built async client,
            never closed by this object; a User-Agent it sets is kept. When
            omitted one is created with the object and closed by
            :meth:`aclose`.

    The ``httpx`` client, the User-Agent, the throttle and the retries come
    from wrapkit's :class:`~wrapkit.client.AsyncBaseClient`.
    """

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = _TIMEOUT,
        requests_per_second: float | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """
        This method initialises the async client; see the class docstring for the arguments.

        Args:
            api_key (str | None): API key, or ``None`` to read ``EIA_API_KEY``.
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Network-request rate, at most
                that of :data:`RATE_LIMIT`; ``None`` for the limit's rate.
            client (httpx.AsyncClient | None): Optional pre-built async client.
        """
        # Same limit and key as the sync client, so both share one budget.
        super().__init__(
            api_key=api_key,
            timeout=timeout,
            requests_per_second=requests_per_second,
            session=client,
        )
        self.user_agent = _USER_AGENT
        self._meta_cache: dict[str, dict[str, Any]] = {}

    def _params(self, extra: Iterable[tuple[str, str]] = ()) -> list[tuple[str, str]]:
        """
        This method builds the base parameter list, injecting the (validated) API key.

        A client that replays a snapshot needs no key; wrapkit then gives a
        stand-in, which is never sent.

        Args:
            extra (Iterable[tuple[str, str]]): Additional (name, value) pairs to
                append after the ``api_key`` pair.

        Returns:
            list[tuple[str, str]]: The parameter list starting with the API key.

        Raises:
            ValueError: If no API key was configured.
        """
        if not self.api_key and not self._replaying:
            msg = (
                "No EIA API key configured. Pass api_key=... or set the "
                f"{_ENV_KEY} environment variable. Register for a free key at "
                "https://www.eia.gov/opendata/."
            )
            raise ValueError(msg)
        return [("api_key", self.api_key or self._require_key()), *extra]

    async def _request(
        self, endpoint: str, params: Sequence[tuple[str, str]]
    ) -> dict[str, Any]:
        """
        This method performs one async GET against the API and returns its ``response`` object.

        The sync/async twin of :meth:`EIA._request`: it throttles, calls the
        API over httpx, surfaces the API's top-level ``error`` field as a clear
        exception and returns the payload's ``response``. HTTP errors are
        re-raised with the key masked, as in the sync client.

        Args:
            endpoint (str): The route path to request, below the base URL and
                already including any ``/data`` or ``/facet/<id>`` suffix.
            params (Sequence[tuple[str, str]]): Request parameters as
                (name, value) pairs. The ``api_key`` pair must be present.

        Returns:
            dict[str, Any]: The decoded ``response`` object from the payload.

        Raises:
            RuntimeError: If the API returns an ``error`` field.
        """  # ruff: ignore[extraneous-docstring-exception] - raised by _decode_json
        resp = await self._send("GET", endpoint, params=list(params))
        return self._decode_json(resp, endpoint)

    async def metadata(self, route: str = "") -> dict[str, Any]:
        """
        This method returns the raw metadata object for a route (async :meth:`EIA.metadata`).

        Args:
            route (str): Route path, ``""`` for the top level. Any trailing
                ``/data`` is ignored.

        Returns:
            dict[str, Any]: The decoded metadata ``response`` object.
        """
        route = _norm_route(route)
        if route in self._meta_cache:
            return self._meta_cache[route]
        meta = await self._request(route, self._params())
        self._meta_cache[route] = meta
        return meta

    async def browse(self, route: str = "") -> pd.DataFrame:
        """
        This method lists the child routes beneath a route (async :meth:`EIA.browse`).

        Args:
            route (str): Route path to list beneath (``""`` for the top level).

        Returns:
            pd.DataFrame: Columns ``[id, name, description]`` (empty at a leaf).
        """
        return _routes_frame(await self.metadata(route))

    async def frequencies(self, route: str) -> pd.DataFrame:
        """
        This method lists a dataset's frequencies (async :meth:`EIA.frequencies`).

        Args:
            route (str): Dataset route path.

        Returns:
            pd.DataFrame: One row per supported frequency.
        """
        meta = await self.metadata(route)
        return pd.DataFrame(meta.get("frequency", []))

    async def facets(self, route: str) -> pd.DataFrame:
        """
        This method lists a dataset's facets (async :meth:`EIA.facets`).

        Args:
            route (str): Dataset route path.

        Returns:
            pd.DataFrame: One row per facet (filtering dimension).
        """
        meta = await self.metadata(route)
        return pd.DataFrame(meta.get("facets", []))

    async def data_columns(self, route: str) -> pd.DataFrame:
        """
        This method lists a dataset's value columns (async :meth:`EIA.data_columns`).

        Args:
            route (str): Dataset route path.

        Returns:
            pd.DataFrame: Columns ``[id, alias, units]``, one row per column.
        """
        return _data_columns_frame(await self.metadata(route))

    async def facet_values(self, route: str, facet_id: str) -> pd.DataFrame:
        """
        This method lists a facet's allowed values (async :meth:`EIA.facet_values`).

        Args:
            route (str): Dataset route path.
            facet_id (str): The facet whose values to enumerate.

        Returns:
            pd.DataFrame: One row per facet value.
        """
        route = _norm_route(route)
        meta = await self._request(f"{route}/facet/{facet_id}", self._params())
        return pd.DataFrame(meta.get("facets", []))

    async def _resolve_data(
        self, route: str, data: str | Iterable[str] | None
    ) -> list[str]:
        """
        This method resolves requested value columns, defaulting to all (async twin).

        Args:
            route (str): Dataset route path.
            data (str | Iterable[str] | None): One column, several, or ``None``.

        Returns:
            list[str]: The value-column ids to request.
        """
        if data is None:
            frame = await self.data_columns(route)
            return frame["id"].tolist()
        if isinstance(data, str):
            return [data]
        return list(data)

    @overload
    async def get_data(
        self,
        route: str,
        data: str | Iterable[str] | None = ...,
        facets: Mapping[str, str | Iterable[str]] | None = ...,
        frequency: str | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        sort: Sequence[tuple[str, str]] | None = ...,
        offset: int = ...,
        length: int = ...,
        max_rows: int | None = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    async def get_data(
        self,
        route: str,
        data: str | Iterable[str] | None = ...,
        facets: Mapping[str, str | Iterable[str]] | None = ...,
        frequency: str | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        sort: Sequence[tuple[str, str]] | None = ...,
        offset: int = ...,
        length: int = ...,
        max_rows: int | None = ...,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    @overload
    async def get_data(
        self,
        route: str,
        data: str | Iterable[str] | None = ...,
        facets: Mapping[str, str | Iterable[str]] | None = ...,
        frequency: str | None = ...,
        start: str | None = ...,
        end: str | None = ...,
        sort: Sequence[tuple[str, str]] | None = ...,
        offset: int = ...,
        length: int = ...,
        max_rows: int | None = ...,
        *,
        tidy: bool = ...,
        as_polars: bool,
    ) -> pd.DataFrame | pl.DataFrame: ...

    async def get_data(
        self,
        route: str,
        data: str | Iterable[str] | None = None,
        facets: Mapping[str, str | Iterable[str]] | None = None,
        frequency: str | None = None,
        start: str | None = None,
        end: str | None = None,
        sort: Sequence[tuple[str, str]] | None = None,
        offset: int = 0,
        length: int = _MAX_LENGTH,
        max_rows: int | None = None,
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        This method fetches a dataset's rows into a tidy DataFrame (async :meth:`EIA.get_data`).

        Behaves exactly like the sync method — same arguments, pagination, facet
        encoding, number coercion and parsed ``date`` column — but awaits each
        page, so multiple ``get_data`` calls can run concurrently.

        Args:
            route (str): Dataset route path; any trailing ``/data`` is ignored.
            data (str | Iterable[str] | None): Value column(s); ``None`` for all.
            facets (Mapping[str, str | Iterable[str]] | None): Facet filters.
            frequency (str | None): Periodicity; ``None`` uses the default.
            start (str | None): Inclusive lower period bound.
            end (str | None): Inclusive upper period bound.
            sort (Sequence[tuple[str, str]] | None): Sort keys; defaults to
                ``[("period", "asc")]``, with ``period`` and the facet ids
                appended as tie-breakers (see :meth:`EIA.get_data`).
            offset (int): Starting row offset (pagination is automatic).
            length (int): Page size per request, capped at 5000.
            max_rows (int | None): Stop after this many rows; ``None`` for all.
            tidy (bool): Return the tidy long shape (see :meth:`EIA.get_data`).
            as_polars (bool): Return a ``polars.DataFrame``; needs the optional
                ``polars`` extra.

        Returns:
            pd.DataFrame | pl.DataFrame: The result, identical in shape to the
            sync client for the same arguments.

        Raises:
            ValueError: If ``length`` is not positive, a facet has no values, or
                ``start`` or ``end`` is not a period or has two readings.
        """
        if length <= 0:
            msg = f"length must be a positive integer, got {length}."
            raise ValueError(msg)
        start, end = _period_bound(start, "start"), _period_bound(end, "end")
        # Listed once: a generator would be empty on the second page.
        facets = _facet_lists(facets)

        route = _norm_route(route)
        columns = await self._resolve_data(route, data)
        # Period then every facet, so pages never repeat or skip a row.
        sort = _total_sort(sort, await self.metadata(route))
        page = min(length, _MAX_LENGTH)

        rows: list[dict[str, Any]] = []
        pages = 0
        while True:
            extra = _encode_data_params(
                columns=columns,
                facets=facets,
                frequency=frequency,
                start=start,
                end=end,
                sort=sort,
                offset=offset,
                length=page,
            )
            resp = await self._request(f"{route}/data", self._params(extra))
            batch = resp.get("data", []) or []
            rows.extend(batch)
            pages += 1
            total = resp.get("total")
            _log.debug(
                "%s: page %d, %d rows (%d of %s so far)",
                route,
                pages,
                len(batch),
                len(rows),
                total if total is not None else "?",
            )
            if max_rows is not None and len(rows) >= max_rows:
                rows = rows[:max_rows]
                break
            if len(batch) < page:
                break
            offset += page
            if total is not None and offset >= int(total):
                break
        _log.info("Fetched %d rows from %s in %d page(s)", len(rows), route, pages)
        return _finish(
            _rows_to_frame(rows, columns),
            columns,
            _facet_ids(await self.metadata(route)),
            tidy=tidy,
            as_polars=as_polars,
        )


# The async client is also reachable as ``EIA.AsyncAPI`` for parity with the
# sync entry point (mirrors fedfred's ``FredAPI.AsyncAPI``).
EIA.AsyncAPI = AsyncEIA
