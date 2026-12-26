"""This module turns EIA answers into DataFrames: route and column listings, rows, dates and the tidy shape (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

import logging  # For the warning about text in the tidy shape
import re  # For recognising facet label columns
from typing import TYPE_CHECKING, Any  # For type hints

import pandas as pd  # For building and reshaping the DataFrames
from wrapkit.frames import (  # Shared tidy-shape helpers.
    as_polars,  # For the polars conversion
    empty_tidy,  # For the empty tidy frame
    snake,  # For snake-case dimension names
    tidy_frame,  # For the shared tidy shape
)

if TYPE_CHECKING:
    # Imported only for type checking to keep the runtime import graph small;
    # these names are used purely in annotations.
    from collections.abc import (  # For argument types
        Collection,
        Iterable,
        Mapping,
        Sequence,
    )

    # polars is an optional extra, imported lazily at runtime (``_as_polars``).
    import polars as pl  # For the polars return type

# Below the package logger, whose handlers therefore get its records.
_log = logging.getLogger(__name__)


def _routes_frame(meta: Mapping[str, Any]) -> pd.DataFrame:
    """
    This function builds the child-route DataFrame from a route's metadata object.

    Args:
        meta (Mapping[str, Any]): A decoded metadata ``response`` object.

    Returns:
        pd.DataFrame: Columns ``[id, name, description]``, one row per child
        route (empty when the route is a leaf dataset).
    """
    rows = [
        {
            "id": str(r.get("id", "")),
            "name": str(r.get("name", "")),
            "description": str(r.get("description", "")),
        }
        for r in meta.get("routes", [])
    ]
    return pd.DataFrame(rows, columns=["id", "name", "description"])


def _data_columns_frame(meta: Mapping[str, Any]) -> pd.DataFrame:
    """
    This function builds the value-column DataFrame from a dataset's metadata object.

    Args:
        meta (Mapping[str, Any]): A decoded metadata ``response`` object.

    Returns:
        pd.DataFrame: Columns ``[id, alias, units]`` (missing pieces blank), one
        row per available value column.
    """
    # Most datasets map each column id to an ``{alias, units}`` dict, but some
    # (e.g. petroleum/natural-gas price routes) carry an empty list as the value
    # instead — the label and unit live on the data rows, not here. So coerce a
    # non-dict ``info`` to blank metadata rather than calling ``.get`` on it,
    # which would raise for such routes.
    cols = meta.get("data", {})
    cols = cols if isinstance(cols, dict) else {}
    rows = [
        {
            "id": key,
            "alias": str(info.get("alias", "")) if isinstance(info, dict) else "",
            "units": str(info.get("units", "")) if isinstance(info, dict) else "",
        }
        for key, info in cols.items()
    ]
    return pd.DataFrame(rows, columns=["id", "alias", "units"])


def _parse_period_series(period: pd.Series) -> pd.Series:
    """
    This function parses EIA period labels of any frequency into period-start Timestamps.

    Labels vary by frequency: a bare year (``"2020"``), a month (``"2020-03"``),
    a quarter (``"2020-Q1"``), a date (``"2020-03-15"``) or an hour
    (``"2020-03-15T05"``, in UTC). Quarters map to their first month. A
    ``local-hourly`` label carries its UTC offset (``"2020-03-15T05-05"``) and
    is converted to UTC, so the result stays naive UTC like plain hourly labels
    and the repeated hour of a DST change stays distinct. Everything else uses
    pandas' mixed-format parser. Unparseable labels become ``NaT``.

    Args:
        period (pd.Series): The raw ``period`` column returned by the API.

    Returns:
        pd.Series: Period-start Timestamps, with unparseable labels as ``NaT``.
    """
    s = period.astype("string")
    out = pd.Series(pd.NaT, index=s.index, dtype="datetime64[ns]")

    # Quarterly labels ("2020-Q1") have no calendar day, so map each to the first
    # month of its quarter: Q1->Jan, Q2->Apr, Q3->Jul, Q4->Oct.
    is_q = s.str.contains("Q", case=False, na=False)
    if is_q.any():
        parts = s[is_q].str.extract(r"(\d{4}).*?[Qq]([1-4])")
        months = (parts[1].astype(int) - 1) * 3 + 1
        out.loc[is_q] = pd.to_datetime(
            {"year": parts[0].astype(int), "month": months, "day": 1}
        ).to_numpy()

    # Local-hourly labels end in the hour's UTC offset ("2024-11-03T01-05").
    # Parse them as UTC and drop the zone: the column stays naive (as for plain
    # hourly labels, which are UTC), and the two 01:00 hours of a DST fall-back
    # day (offsets -04 and -05) map to different instants instead of crashing
    # the parser with mixed offsets.
    is_local = s.str.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}[+-]\d{2}", na=False)
    if is_local.any():
        out.loc[is_local] = (
            pd.to_datetime(s[is_local] + "00", format="%Y-%m-%dT%H%z", utc=True)
            .dt.tz_localize(None)
            .to_numpy()
        )

    # Everything else (year/month/date/hour) parses directly; "mixed" opts in to
    # per-element inference so heterogeneous labels do not warn.
    rest = ~is_q & ~is_local
    if rest.any():
        out.loc[rest] = pd.to_datetime(
            s[rest], errors="coerce", format="mixed"
        ).to_numpy()
    return out


# What EIA writes instead of a figure that is not available, withheld, not
# applicable, too small, too uncertain or not meaningful (in lower case).
_NO_FIGURE = frozenset(
    {
        *("", "-", "--", "---", ".", "*", "(s)", "s", "w", "q", "nm"),
        *("na", "n/a", "nan", "null", "none"),
        *("not available", "not applicable", "not meaningful", "withheld"),
    }
)


def _is_text_column(frame: pd.DataFrame, col: str) -> bool:
    """
    This function tells whether a value column holds text, such as a date, a county or a company.

    EIA sends every cell as a string, and its metadata do not say which value
    columns are numbers. A column with a unit is one: it has a
    ``<column>-units`` companion, or it is the column ``value`` of a route with
    one unit column. Any other column (a latitude, a county, an operating
    date) is text if one of its cells is neither a number nor one of the marks
    that EIA writes for a missing figure.

    Args:
        frame (pd.DataFrame): All rows of an answer, or of a stored file.
        col (str): A value column of ``frame``.

    Returns:
        bool: ``True`` for a column of text.
    """
    if col == "value" or f"{col}{_UNITS_SUFFIX}" in frame.columns:
        return False
    cells = frame[col]
    words = cells[cells.notna() & pd.to_numeric(cells, errors="coerce").isna()]
    return not words.astype(str).str.strip().str.lower().isin(_NO_FIGURE).all()


def _number_columns(
    fresh: pd.DataFrame, columns: Iterable[str], stored: pd.DataFrame | None = None
) -> list[str]:
    """
    This function lists the value columns that hold numbers, in the fetched and the stored rows.

    Args:
        fresh (pd.DataFrame): The fetched rows.
        columns (Iterable[str]): The value columns.
        stored (pd.DataFrame | None): The stored rows, as text.

    Returns:
        list[str]: The columns whose stored text can be read as numbers without
        losing any of it.
    """
    return [
        col
        for col in columns
        if col in fresh.columns
        and pd.api.types.is_numeric_dtype(fresh[col])
        and (stored is None or col not in stored or not _is_text_column(stored, col))
    ]


def _rows_to_frame(rows: list[dict[str, Any]], columns: list[str]) -> pd.DataFrame:
    """
    This function assembles the tidy DataFrame from accumulated rows (shared by both clients).

    Coerces the requested value columns to numbers (the API returns them as
    strings) and inserts a parsed ``date`` column ahead of the raw ``period``. A
    column of text keeps its cells as sent; which columns those are is decided
    on all pages together (see :func:`_is_text_column`). An empty result yields
    an empty frame.

    Args:
        rows (list[dict[str, Any]]): Accumulated raw row dictionaries.
        columns (list[str]): The requested value-column ids to coerce.

    Returns:
        pd.DataFrame: The tidy result described in :meth:`EIA.get_data`.
    """
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    # Value cells arrive as strings; coerce the requested measures to numbers
    # (leaving their "<col>-units" companions as text).
    for col in columns:
        if col in frame.columns and not _is_text_column(frame, col):
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
    # Add a parsed calendar date ahead of the API's native period label.
    if "period" in frame.columns:
        frame.insert(0, "date", _parse_period_series(frame["period"]))
    return frame


# Suffix of the per-measure unit columns the API pairs with each value column
# (``price`` -> ``price-units``).
_UNITS_SUFFIX = "-units"

# Facet label columns end in "Description"/"Name"/"-name"/"-description"
# (``stateDescription``, ``sectorName``, ``area-name``, ...); the API places each
# one straight after the facet id it describes.
_LABEL_COLUMN = re.compile(r"(description|name)$", re.IGNORECASE)

# A unit column shared by every measure of a row: ``units`` on some routes,
# ``unit`` or ``Unit`` on others. Where ``unit`` is a facet (the ``international``
# routes) the API adds its label (``unitName``) and one observation can come in
# several units. A facet ``unit`` without a label is no unit of measurement but
# the code of a generating unit (the generator inventory).
_LONE_UNIT = re.compile(r"units?", re.IGNORECASE)
_UNIT_LABEL = re.compile(r"units?[-_]?(name|description)", re.IGNORECASE)
_UNIT_DIMENSION = "unit_id"

# The fixed leading and trailing columns of the tidy shape.
_TIDY_VALUE_COLUMNS = ("value", "unit")


_snake = snake


def _unit_columns(
    frame: pd.DataFrame, columns: Sequence[str]
) -> tuple[str | None, str | None]:
    """
    This function finds the unit column shared by all measures, and its label column.

    Args:
        frame (pd.DataFrame): The default-shape frame from :meth:`EIA.get_data`.
        columns (Sequence[str]): The requested value-column ids.

    Returns:
        tuple[str | None, str | None]: The ``unit``/``units`` column and the
        column with its label (``unitName``); ``None`` for one the frame lacks.
        The label is only looked for beside a unit column.
    """
    names = [c for c in map(str, frame.columns) if c not in columns]
    unit = next((c for c in names if _LONE_UNIT.fullmatch(c)), None)
    if unit is None:
        return None, None
    return unit, next((c for c in names if _UNIT_LABEL.fullmatch(c)), None)


def _dimension_map(
    frame: pd.DataFrame, columns: Sequence[str], facets: Collection[str] = ()
) -> dict[str, str]:
    """
    This function maps a raw frame's facet columns to their tidy dimension names.

    Every column that is not the date/period, a requested value column or a unit
    column is a facet column. A facet *id* keeps its (snake_cased) name; a label
    column (one ending in ``Description``/``Name``) that directly follows an id
    becomes ``<id>_name``, so ``stateid, stateDescription`` maps to
    ``stateid, stateid_name``. A label with no id in front of it is kept as a
    dimension in its own right. A shared unit column is a dimension
    (``unit_id``) only where it is a facet: the metadata say so, or it has a
    label. The same observation can then appear in several units.

    Args:
        frame (pd.DataFrame): The default-shape frame from :meth:`EIA.get_data`.
        columns (Sequence[str]): The requested value-column ids.
        facets (Collection[str]): The facet ids of the route's metadata.

    Returns:
        dict[str, str]: Raw column name -> tidy dimension name, in column order.
    """
    unit, unit_label = _unit_columns(frame, columns)
    skip = {"date", "period", unit_label, *columns}
    mapping: dict[str, str] = {}
    last_id: str | None = None
    for col in map(str, frame.columns):
        if col in skip or col.endswith(_UNITS_SUFFIX):
            continue
        if col == unit:
            if unit_label is not None or unit in facets:
                mapping[col] = _UNIT_DIMENSION
            last_id = None
            continue
        if _LABEL_COLUMN.search(col) and last_id is not None:
            # The label of the facet id just before it; only one label per id.
            mapping[col] = f"{last_id}_name"
            last_id = None
            continue
        mapping[col] = last_id = _snake(col)
    return mapping


def _to_tidy(
    frame: pd.DataFrame, columns: Sequence[str], facets: Collection[str] = ()
) -> pd.DataFrame:
    """
    This function reshapes a default :meth:`EIA.get_data` frame into the shared tidy shape.

    Shared by the sync and async clients. Each requested measure is melted into
    its own block of rows: the facet columns become the dimensions (ids under
    their snake_case names, labels as ``<id>_name``), the measure id goes into a
    ``variable`` column, its number into ``value`` and its unit from the paired
    ``<measure>-units`` column (or the route's one ``units`` or ``unit`` column,
    by its label where it has one) into ``unit``. The raw ``period`` label is dropped; ``date`` is its parsed period start.
    ``value`` holds numbers only: the rows of a measure that is text have none,
    and a warning names such measures.

    Args:
        frame (pd.DataFrame): The default-shape frame from :meth:`EIA.get_data`.
        columns (Sequence[str]): The requested value-column ids.
        facets (Collection[str]): The facet ids of the route's metadata.

    Returns:
        pd.DataFrame: Columns ``date``, the dimension columns, ``variable``,
        ``value`` (float64) and ``unit`` (string, ``<NA>`` when absent), sorted
        by the dimensions then ``date`` with a fresh index.
    """
    dims = _dimension_map(frame, columns, facets)
    dim_cols = [*dims.values(), "variable"]
    measures = [c for c in columns if c in frame.columns]
    if frame.empty or not measures:
        # Nothing to melt: return the empty tidy shape with its dtypes.
        return empty_tidy(dim_cols)
    lone_unit, unit_label = _unit_columns(frame, columns)
    if unit_label is None and lone_unit in facets:
        # The code of a generating unit: it says nothing about a latitude.
        lone_unit = None
    if text := [m for m in measures if _is_text_column(frame, m)]:
        _log.warning(
            "The tidy shape holds numbers only, so the rows of %s have no value; "
            "leave out tidy to get the text",
            ", ".join(text),
        )
    dates = (
        frame["date"]
        if "date" in frame.columns
        else pd.Series(pd.NaT, index=frame.index)
    )
    pieces: list[pd.DataFrame] = []
    for measure in measures:
        part = frame[list(dims)].rename(columns=dims)
        part.insert(0, "date", dates)
        part["variable"] = measure
        part["value"] = pd.to_numeric(frame[measure], errors="coerce")
        # Prefer the measure's own "<measure>-units" column; some routes carry
        # a single unit column instead; otherwise the unit is unknown.
        own_unit = f"{measure}{_UNITS_SUFFIX}"
        unit_col = own_unit if own_unit in frame.columns else unit_label or lone_unit
        part["unit"] = frame[unit_col] if unit_col else None
        pieces.append(part)
    # Shared column order, dtypes (blank units become <NA>) and sort.
    return tidy_frame(pd.concat(pieces, ignore_index=True), dim_cols)


def _as_polars(frame: pd.DataFrame) -> pl.DataFrame:
    """
    This function converts a pandas result to a polars DataFrame, importing polars lazily.

    polars is an optional extra, so it is only imported when a caller asks for
    ``as_polars=True``; without it, the ``ImportError`` names the ``polars``
    extra to install.

    Args:
        frame (pd.DataFrame): The pandas result to convert.

    Returns:
        pl.DataFrame: ``polars.from_pandas(frame)``.
    """
    return as_polars(frame, "pyeia-client")


def _finish(
    frame: pd.DataFrame,
    columns: Sequence[str],
    facets: Collection[str],
    *,
    tidy: bool,
    as_polars: bool,
) -> pd.DataFrame | pl.DataFrame:
    """
    This function applies the opt-in output options to a default-shape result.

    Shared by the sync and async ``get_data``.

    Args:
        frame (pd.DataFrame): The default-shape result.
        columns (Sequence[str]): The requested value-column ids.
        facets (Collection[str]): The facet ids of the route's metadata.
        tidy (bool): Reshape into the tidy long shape (see :func:`_to_tidy`).
        as_polars (bool): Return a polars DataFrame instead of pandas.

    Returns:
        pd.DataFrame | pl.DataFrame: The result in the requested shape/library.
    """
    if tidy:
        frame = _to_tidy(frame, columns, facets)
    return _as_polars(frame) if as_polars else frame
