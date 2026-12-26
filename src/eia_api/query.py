"""This module builds EIA API v2 requests: route paths, ``/data`` parameters and the sort order (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For recognising date objects
import re  # For recognising the spellings of a period
from collections.abc import Iterable, Mapping  # For checking facet filter shapes
from typing import TYPE_CHECKING, Any  # For type hints

import pandas as pd  # For timestamps and periods

if TYPE_CHECKING:
    # Imported only for type checking to keep the runtime import graph small;
    # these names are used purely in annotations.
    from collections.abc import Sequence  # For argument types


def _norm_route(route: str) -> str:
    """
    This function canonicalises a user-supplied route path (shared by both clients).

    Trims surrounding slashes/whitespace and drops a trailing ``/data`` segment,
    so ``"/electricity/retail-sales/data/"`` and ``"electricity/retail-sales"``
    address the same node. The ``/data`` and ``/facet`` suffixes are appended by
    the client, never by the caller.

    Args:
        route (str): The route path as supplied by the caller.

    Returns:
        str: The cleaned route with no leading/trailing slash and no trailing
        ``/data`` segment.
    """
    cleaned = route.strip().strip("/")
    if cleaned.endswith("/data"):
        cleaned = cleaned[: -len("/data")].strip("/")
    return cleaned


# The forms in which EIA writes a period, sent as they are: 2026, 2026-01,
# 2026-Q1, 2026-01-15 and 2026-01-15T03 (with an offset for local hours).
_EIA_PERIOD = re.compile(
    r"\d{4}(-Q[1-4]|-\d{2}|-\d{2}-\d{2}(T\d{2}(:\d{2}){0,2}(Z|[+-]\d{2}(:?\d{2})?)?)?)?",
    re.IGNORECASE,
)

# Other spellings of a quarter, a month or a day. "last" holds the day and the
# month of a date that ends in its year, in either order. A year and a month are
# not joined by a dot: the command line reads 2026.10 as the number 2026.1.
_OTHER_PERIODS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(?P<year>\d{4})[-/ ]?Q(?P<quarter>[1-4])",
        r"(?:Q(?P<quarter>[1-4])|(?P<first>[1-4])Q)[-/ ]?(?P<year>\d{4})",
        r"(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})?",
        r"(?P<year>\d{4})[-/](?P<month>\d{1,2})",
        r"(?P<year>\d{4})[-/.](?P<month>\d{1,2})[-/.](?P<day>\d{1,2})",
        r"(?P<month>\d{1,2})[-/](?P<year>\d{4})",
        r"(?P<last>\d{1,2}[-/.]\d{1,2})[-/.](?P<year>\d{4})",
    )
)

# How a date and time object prints.
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}[ T][\d:.]+")

# A date with the name of a month and the year in full, which pandas reads.
_NAMED_MONTH = re.compile(
    r"(?=.*\b\d{4}\b).*\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b.*",
    re.IGNORECASE,
)

_MONTHS_A_YEAR = 12


def _spelled_period(text: str) -> str | None:
    """
    This function rewrites a period in EIA's form, if it can be read in one way only.

    Args:
        text (str): A period in another spelling than EIA's.

    Returns:
        str | None: ``2026-01-15`` for ``15/01/2026``, ``2026-Q1`` for
        ``1Q2026``, ``2026-01`` for ``January 2026``. ``None`` for text that is
        not recognised or can be read in two ways (``01/11/2026``). A date that
        does not exist raises ``ValueError``.
    """
    if _NAMED_MONTH.fullmatch(text):
        named = pd.Period(text)
        return named.strftime({"M": "%Y-%m", "D": "%Y-%m-%d"}[named.freqstr])
    match = next(filter(None, (r.fullmatch(text) for r in _OTHER_PERIODS)), None)
    if match is None:
        return None
    found = match.groupdict()
    if quarter := found.get("quarter") or found.get("first"):
        return f"{found['year']}-Q{quarter}"
    month, day = found.get("month"), found.get("day")
    if last := found.get("last"):
        month, day = sorted(re.split(r"\D", last), key=int)
        if int(month) < int(day) <= _MONTHS_A_YEAR:
            return None  # Either number could be the month.
    date = dt.date(int(found["year"]), int(month or 1), int(day or 1)).isoformat()
    return date if day else date[: len("2026-01")]


def _eia_period(value: object) -> str | None:
    """
    This function writes a period in EIA's form.

    Args:
        value (object): The period, as for :func:`_period_bound`.

    Returns:
        str | None: The period; ``None`` if it cannot be told. What pandas
        cannot read raises ``ValueError`` or ``KeyError``.
    """
    # A float is a year and a month that lost their last zero (2026.10).
    text = "" if isinstance(value, float) else str(value).strip()
    if _EIA_PERIOD.fullmatch(text):
        return text
    if not (isinstance(value, dt.date) or _TIMESTAMP.fullmatch(text)):
        return _spelled_period(text)
    stamp = pd.Timestamp(value if isinstance(value, dt.date) else text)
    if stamp.tzinfo is not None:
        stamp = stamp.tz_convert("UTC")
    if stamp == stamp.floor("D"):
        return stamp.strftime("%Y-%m-%d")
    return stamp.strftime("%Y-%m-%dT%H") if stamp == stamp.floor("h") else None


def _period_bound(value: object, name: str) -> str | None:
    """
    This function returns a ``start`` or ``end`` bound in EIA's form.

    Text in one of EIA's own forms is sent as it is. Another spelling is
    rewritten when it can be read in one way only, and refused otherwise: EIA
    would reject it or read it its own way.

    Args:
        value (object): The bound: text, a year as a number, a date, a
            datetime or a pandas timestamp or period. A time with a zone is
            converted to UTC, as EIA's hours are.
        name (str): ``"start"`` or ``"end"``, for the message.

    Returns:
        str | None: The bound, or ``None`` for ``None`` and empty text.

    Raises:
        ValueError: If the bound is not a period, or can be read in two ways.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        period = _eia_period(value)
    except (KeyError, ValueError):
        period = None  # No such date, or one that pandas cannot read.
    if period is None:
        msg = (
            f"Cannot tell which period {name}={value!r} is. Write it as EIA does: "
            "2026, 2026-01, 2026-Q1, 2026-01-15 (year, month, day) or 2026-01-15T03."
        )
        raise ValueError(msg)
    return period


def _refuse_reversed(start: object, end: object) -> None:
    """
    This function refuses a ``start`` after the ``end``, for which there are no rows.

    The file writers call it: they would replace a good file by an empty one.

    Args:
        start (object): The lower bound, as given by the caller.
        end (object): The upper bound.

    Raises:
        ValueError: If ``start`` begins after ``end`` is over, or if either is
            not a period.
    """
    first, last = _period_bound(start, "start"), _period_bound(end, "end")
    if first is None or last is None:
        return
    # A year and a month, or a month and a day, are compared as far as the
    # shorter one goes; a quarter by its first and its last month.
    quarter = re.compile(r"-Q([1-4])", re.IGNORECASE)
    first = quarter.sub(lambda q: f"-{int(q[1]) * 3 - 2:02}", first)
    last = quarter.sub(lambda q: f"-{int(q[1]) * 3:02}", last)
    size = min(len(first), len(last), len("2026-01-15T03"))
    if first[:size].upper() > last[:size].upper():
        msg = f"start={start!r} is after end={end!r}, so no period lies between them."
        raise ValueError(msg)


def _facet_lists(
    facets: Mapping[str, str | Iterable[str]] | None,
) -> dict[str, list[str]]:
    """
    This function lists the values of every facet filter as text.

    It is done once per query: a generator is empty after the first of several
    pages.

    Args:
        facets (Mapping[str, str | Iterable[str]] | None): Facet filters: a
            value, or a list, set, array, column or generator of values.

    Returns:
        dict[str, list[str]]: Facet id to values; empty for ``None``.

    Raises:
        ValueError: If ``facets`` is not a mapping (for example the raw text of
            a CLI ``--facets`` value that could not be parsed), or if a facet is
            given an empty list of values.
    """
    if facets is not None and not isinstance(facets, Mapping):
        msg = (
            "facets must be a mapping of facet id to value(s), such as "
            f"{{stateid: [CO, TX]}}; got {type(facets).__name__} {facets!r}."
        )
        raise ValueError(msg)
    lists: dict[str, list[str]] = {}
    for facet_id, values in (facets or {}).items():
        # Accept a single value (a plain string, or a number such as a plant
        # id that the CLI parsed as an int), not only an iterable.
        if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
            items: list[object] = [values]
        else:
            items = list(values)
        if not items:
            # An empty list would drop the filter and fetch every value.
            msg = (
                f"facets[{facet_id!r}] is an empty list; pass at least one value, "
                "or leave the facet out to fetch all of its values."
            )
            raise ValueError(msg)
        lists[facet_id] = [str(v) for v in items]
    return lists


def _encode_data_params(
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
    This function encodes a data query into the API's bracketed query parameters.

    The EIA API expects repeated bracketed keys (``data[]``, ``facets[<id>][]``,
    ``sort[<i>][column]``), represented here as a list of (name, value) pairs so
    the HTTP client sends each occurrence. See :meth:`EIA.get_data` for meanings.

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
    params: list[tuple[str, str]] = []
    if frequency:
        params.append(("frequency", frequency))
    params.extend(("data[]", col) for col in columns)
    for facet_id, values in _facet_lists(facets).items():
        params.extend((f"facets[{facet_id}][]", v) for v in values)
    if start:
        params.append(("start", str(start)))
    if end:
        params.append(("end", str(end)))
    for i, (column, direction) in enumerate(sort):
        params.extend(
            [(f"sort[{i}][column]", column), (f"sort[{i}][direction]", direction)]
        )
    params.extend([("offset", str(offset)), ("length", str(length))])
    return params


def _facet_ids(meta: Mapping[str, Any]) -> list[str]:
    """
    This function lists the facet ids that a dataset's metadata name.

    Args:
        meta (Mapping[str, Any]): The dataset's metadata (its ``facets`` list).

    Returns:
        list[str]: The ids, in the metadata's order.
    """
    return _listed_ids(meta, "facets")


def _listed_ids(meta: Mapping[str, Any], name: str) -> list[str]:
    """
    This function lists the ids of one of the lists in a dataset's metadata.

    Args:
        meta (Mapping[str, Any]): The dataset's metadata.
        name (str): The list, ``"facets"`` or ``"frequency"``.

    Returns:
        list[str]: The ids, in the metadata's order.
    """
    return [
        str(item["id"])
        for item in meta.get(name, []) or []
        if isinstance(item, dict) and item.get("id")
    ]


def _total_sort(
    sort: Sequence[tuple[str, str]] | None, meta: Mapping[str, Any]
) -> list[tuple[str, str]]:
    """
    This function extends the sort keys so they put every row of a dataset in one fixed order.

    The API pages with ``offset``/``length``, so rows that tie on every sort key
    may come back in a different order from one page to the next and be
    repeated or skipped at a page boundary. A row is identified by its period
    and its facet values, so ``period`` and then each facet id from the route's
    metadata are appended (ascending) after the caller's keys, unless already
    there. With no ``sort`` the keys start from ``period`` ascending.

    Args:
        sort (Sequence[tuple[str, str]] | None): The caller's
            ``(column, direction)`` keys, or ``None`` for the default.
        meta (Mapping[str, Any]): The dataset's metadata (its ``facets`` list).

    Returns:
        list[tuple[str, str]]: The caller's keys followed by the tie-breakers.
    """
    keys = list(sort or [("period", "asc")])
    named = {column for column, _ in keys}
    for column in ["period", *_facet_ids(meta)]:
        if column not in named:
            keys.append((column, "asc"))
            named.add(column)
    return keys
