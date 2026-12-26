"""This module handles incremental updates: which rows are the same observation, which frequency a file holds, and replacing a file (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

import os  # For telling Windows from other systems
import re  # For recognising descriptive columns
import secrets  # For a folder name that is not in use
import shutil  # For copying the file and its mode, and removing the folder
from contextlib import contextmanager  # For the draft of a file
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For comparing keys and dates
from wrapkit.incremental import key_strings  # For comparing keys as text

from eia_api.frames import (
    _LONE_UNIT,  # For a unit column shared by all measures
    _UNIT_DIMENSION,  # For the tidy name of the unit facet
    _UNIT_LABEL,  # For the label of a unit
    _parse_period_series,  # For parsing period labels
    _snake,  # For the tidy names of facets
)

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Sequence  # For argument types

    # polars is an optional extra, imported lazily at runtime (``_as_polars``).
    from pathlib import Path  # For the file path type


def _has_content(path: Path) -> bool:
    """
    This function tells whether a file exists and holds anything besides whitespace.

    :meth:`EIA.update_csv` treats a missing, zero-byte or blank file (such as the
    lone newline earlier versions wrote for an empty first fetch) as no existing
    data, so the next run writes the full extract instead of failing to parse it.

    Args:
        path (Path): The CSV path to inspect.

    Returns:
        bool: ``True`` when the file exists and its start is not blank.
    """
    if not path.exists():
        return False
    # Reading the first bytes is enough: a real CSV starts with its header.
    with path.open("rb") as handle:
        return bool(handle.read(64).strip())


# --------------------------------------------------------------------------- #
# Which rows are the same observation
# --------------------------------------------------------------------------- #
# A description that the label pattern of the tidy shape does not know
# (``energy-source-desc``); it follows the id that it describes.
_DESCRIPTION = re.compile(r"desc$", re.IGNORECASE)


def _identity(
    frame: pd.DataFrame, key_cols: list[str], facets: Collection[str], *, tidy: bool
) -> list[str]:
    """
    This function leaves out of a row's key the columns that only describe the row.

    An observation is identified by its period and its facets. The key of a
    stored row holds every column that is no value, and some of them can change
    for the same observation:

    - a status flag, by its name (``dataFlagId``): EIA lists it among the facets,
      but it says whether the figure is available, and it goes away with the
      figure's arrival;
    - a unit column that the metadata do not list as a facet (``units``), and the
      name of a unit (``unitName``);
    - a description (``energy-source-desc``) right after the id it describes.

    Where two rows of ``frame`` differ in such a column alone, the column does
    tell observations apart, and it stays.

    Args:
        frame (pd.DataFrame): The fetched rows, in either shape.
        key_cols (list[str]): The columns of the row key.
        facets (Collection[str]): The facet ids of the route's metadata.
        tidy (bool): Whether ``frame`` is in the tidy shape.

    Returns:
        list[str]: The columns that identify an observation.
    """
    ids = {_snake(f) if tidy else f for f in facets}
    # A unit with a name beside it is a facet, whatever the metadata say.
    named_unit = any(_UNIT_LABEL.fullmatch(c) for c in key_cols)
    before = dict(zip(frame.columns[1:], frame.columns, strict=False))
    kept: list[str] = []
    for col in key_cols:
        describes = (
            "flag" in col.lower()
            or _UNIT_LABEL.fullmatch(col)
            or (
                col not in ids
                and (
                    (_LONE_UNIT.fullmatch(col) and not named_unit)
                    or (_DESCRIPTION.search(col) and before.get(col) in kept)
                )
            )
        )
        if not describes:
            kept.append(col)
    identity = key_cols
    for col in key_cols:
        rest = [c for c in identity if c != col]
        if (
            col not in kept
            and frame.duplicated(rest).sum() == frame.duplicated(identity).sum()
        ):
            identity = rest
    return identity


def _superseded(
    stored: pd.DataFrame, fresh: pd.DataFrame, key_cols: list[str], identity: list[str]
) -> pd.Series:
    """
    This function marks the stored rows that a fresh row replaces under another key.

    Args:
        stored (pd.DataFrame): The stored rows.
        fresh (pd.DataFrame): The fetched rows.
        key_cols (list[str]): The columns of the row key.
        identity (list[str]): Those that identify an observation
            (:func:`_identity`).

    Returns:
        pd.Series: ``True`` for a stored row whose observation is in ``fresh``,
        but with another flag, unit or description.
    """
    if identity == key_cols or set(stored.columns) != set(fresh.columns):
        # The second case is refused by wrapkit's update_frame.
        return pd.Series(data=False, index=stored.index)

    # key_strings takes the text "12.0" for the number 12, but as codes they are
    # two: a mark at the end keeps them apart.
    codes = [
        c
        for c in key_cols
        if c != "date" and not pd.api.types.is_numeric_dtype(fresh[c])
    ]
    held, new = (
        key_strings(
            frame.assign(**{c: frame[c].astype("string") + "|" for c in codes}),
            key_cols,
        )
        for frame in (stored, fresh)
    )
    in_identity, in_key = (
        pd.Series(
            pd.MultiIndex.from_frame(held[cols]).isin(
                pd.MultiIndex.from_frame(new[cols])
            ),
            index=stored.index,
        )
        for cols in (identity, key_cols)
    )
    return in_identity & ~in_key


def _without_unit_code(fresh: pd.DataFrame, stored: pd.DataFrame) -> pd.DataFrame:
    """
    This function drops the unit code of the tidy shape for stored rows that lack it.

    Version 0.8.0 left the code of a generating unit out of the tidy rows of the
    generator inventory. Plant and generator identify those rows without it, so
    such a file goes on in its own columns.

    Args:
        fresh (pd.DataFrame): The fetched rows, in the tidy shape.
        stored (pd.DataFrame): The stored rows.

    Returns:
        pd.DataFrame: ``fresh``, without ``unit_id`` where ``stored`` has rows
        but no such column and no two fresh rows need it.
    """
    if stored.empty or _UNIT_DIMENSION not in fresh or _UNIT_DIMENSION in stored:
        return fresh
    rest = fresh.drop(columns=_UNIT_DIMENSION)
    keys = [c for c in rest.columns if c not in {"value", "unit"}]
    return fresh if rest.duplicated(keys).any() else rest


# --------------------------------------------------------------------------- #
# Which frequency the stored rows have
# --------------------------------------------------------------------------- #
# The least number of hours between two periods of each frequency.
_HOURS = {
    "hourly": 1,
    "local-hourly": 1,
    "daily": 24,
    "weekly": 7 * 24,
    "monthly": 28 * 24,
    "quarterly": 90 * 24,
    "annual": 365 * 24,
}

# The frequencies whose periods EIA writes in each form (0 for any digit). Other
# forms are those of hours.
_LABELS = {
    "0000": ["annual"],
    "0000-Q0": ["quarterly"],
    "0000-00": ["monthly"],
    "0000-00-00": ["daily", "weekly"],
}

# How many distances between stored dates, and which share of them, must agree
# before a file counts as one of a coarser frequency. A series with gaps, such
# as a company's imports, has periods far apart at any frequency.
_REGULAR_GAPS = 3
_REGULAR_SHARE = 0.9

# The months in which such periods begin. Months with figures at the end of each
# quarter only are not quarters.
_FIRST_MONTHS = {"quarterly": [1, 4, 7, 10], "annual": [1]}


def _possible(fresh: pd.DataFrame, when: str, offered: Collection[str]) -> list[str]:
    """
    This function lists the frequencies that the rows can have.

    Args:
        fresh (pd.DataFrame): The fetched rows.
        when (str): Their column with the date. A raw ``"period"`` shows the
            frequency by its form; only days and weeks look alike.
        offered (Collection[str]): The frequencies that the route's metadata
            list; empty if they list none.

    Returns:
        list[str]: The names, the finest frequency first.
    """
    names = list(_HOURS)
    if when == "period":
        forms = _form(fresh[when]).unique()
        written = {n for f in forms for n in _LABELS.get(f, ["hourly", "local-hourly"])}
        names = [n for n in names if n in written]
    return [n for n in names if n in offered] or names


def _form(period: pd.Series) -> pd.Series:
    """
    This function returns the form of period labels, such as ``0000-00`` for ``2024-01``.

    Args:
        period (pd.Series): The labels.

    Returns:
        pd.Series: The labels with 0 for every digit.
    """
    return period.astype(str).str.upper().str.replace(r"\d", "0", regex=True)


def _frequency_of(hours: float, names: Sequence[str]) -> str:
    """
    This function names the coarsest frequency whose periods can be this close together.

    Args:
        hours (float): The distance between two dates.
        names (Sequence[str]): The possible frequencies, the finest first.

    Returns:
        str: The frequency, such as ``"daily"`` for 72 hours; the finest one if
        the dates are closer together than any allows, as those of two weeks
        with a holiday are.
    """
    return max(
        (name for name in names if _HOURS[name] <= hours),
        key=_HOURS.__getitem__,
        default=names[0],
    )


def _gaps(rows: pd.DataFrame) -> pd.Series:
    """
    This function returns the hours between the successive dates of each series.

    Args:
        rows (pd.DataFrame): The columns ``series`` and ``date``.

    Returns:
        pd.Series: The distances; empty where no series has two dates.
    """
    rows = rows.dropna().drop_duplicates().sort_values(["series", "date"])
    between = rows["date"].diff()[rows["series"].eq(rows["series"].shift())]
    hours: pd.Series = between.dt.total_seconds() / 3600
    return hours


def _dated_series(
    stored: pd.DataFrame, fresh: pd.DataFrame, identity: Sequence[str], when: str
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    This function returns the series and the date of the stored and of the fetched rows.

    Args:
        stored (pd.DataFrame): The stored rows.
        fresh (pd.DataFrame): The fetched rows.
        identity (Sequence[str]): The columns that identify an observation.
        when (str): The one with the date: ``"period"``, or ``"date"`` in the
            tidy shape.

    Returns:
        tuple[pd.DataFrame, pd.DataFrame]: The columns ``series`` and ``date``
        of the stored rows whose series is also fetched, and of the fetched ones.
    """
    if when == "period":
        # Periods of another form (2024 beside 2024-01) replace nothing.
        stored = stored[_form(stored[when]).isin(_form(fresh[when]).unique())]
    keys = [c for c in identity if c != when]
    parts = []
    for frame in (stored, fresh):
        dates = (
            _parse_period_series(frame[when])
            if when == "period"
            else pd.to_datetime(frame[when], errors="coerce", format="ISO8601")
        )
        # A series is told by all of its key columns.
        series = pd.Series("", index=frame.index)
        for text in key_strings(frame, keys).to_dict("series").values():
            series = series + "\x1f" + text
        parts.append(pd.DataFrame({"series": series, "date": dates}))
    old_rows, new_rows = parts
    # Other series in the same file may have another frequency.
    return old_rows[old_rows["series"].isin(new_rows["series"].unique())], new_rows


def _check_frequency(
    stored: pd.DataFrame,
    fresh: pd.DataFrame,
    identity: Sequence[str],
    asked: str | None,
    offered: Collection[str],
    holder: str,
) -> None:
    """
    This function refuses rows of another frequency than the stored ones.

    A week carries the date of its last day, and the tidy shape dates every
    period by its first day, so the rows of one frequency would replace some of
    another. The frequency is not stored; it is told by the distance between
    the dates of one series. Stored rows closer together than the asked
    frequency allows are of a finer one. Stored rows at the regular distance of
    a coarser one are refused if the fresh rows are closer together. One stored
    date per series tells nothing, and is let through. Only the frequencies that
    the route offers count, and in the default shape only those that EIA labels
    in the way of the rows: monthly figures that begin with a January a year are
    not annual ones.

    Args:
        stored (pd.DataFrame): The stored rows.
        fresh (pd.DataFrame): The fetched rows.
        identity (Sequence[str]): The columns that identify an observation.
        asked (str | None): The frequency asked for, or the route's default.
        offered (Collection[str]): The frequencies that the route's metadata list.
        holder (str): What holds the stored rows, for the message.

    Raises:
        ValueError: If the stored rows are of another frequency.
    """
    when = "period" if "period" in identity else "date"
    if stored.empty or not {*identity, when}.issubset(stored.columns):
        return
    held_rows, new_rows = _dated_series(stored, fresh, identity, when)
    held, got = _gaps(held_rows), _gaps(new_rows)
    if held.empty:
        return
    names = _possible(fresh, when, offered)
    has = _frequency_of(held.median(), names)
    # The frequency of the answer, by the query and by its own dates.
    gets = [asked] if asked in names else []
    if not got.empty:
        gets.append(_frequency_of(got.median(), names))
    finer = bool(gets) and _HOURS[has] < min(_HOURS[name] for name in gets)
    coarser = (
        not got.empty
        and _HOURS[gets[-1]] < _HOURS[has]
        and len(held) >= _REGULAR_GAPS
        and sum(_frequency_of(gap, names) == has for gap in held.tolist())
        >= _REGULAR_SHARE * len(held)
        and held_rows["date"].dt.month.isin(_FIRST_MONTHS.get(has, range(13))).all()
    )
    if finer or coarser:
        other = gets[0] if finer else gets[-1]
        msg = (
            f"{holder} holds {has} figures and this query gives {other} ones, which "
            f"would take the place of some of them. Pass frequency={has!r} to go on "
            f"with it, or keep the {other} figures in a file of their own."
        )
        raise ValueError(msg)


# --------------------------------------------------------------------------- #
# Replacing a file
# --------------------------------------------------------------------------- #
@contextmanager
def _replacing(path: Path) -> Generator[Path]:
    """
    This function gives a draft to write, which takes the place of ``path`` once it is complete.

    The draft lies in a folder beside the file, so a write that fails leaves the
    file as it was. The folder is not made with ``tempfile``: on Windows such a
    folder is private, and a file moved out of it stays closed to other
    accounts. For the same reason the draft, which wrapkit writes, is copied
    before it is moved. An existing file keeps its mode, and a symbolic link
    goes on pointing to the file that is replaced.

    Args:
        path (Path): The file to replace.

    Yields:
        Path: The draft, with the file's own name, which tells its compression.
    """
    target = path.resolve() if path.is_symlink() else path
    # A read-only or locked file is refused here, under its own name.
    with target.open("ab"):
        pass
    folder = target.with_name(f".pyeia-{secrets.token_hex(8)}")
    # Mode 0o700 would make the folder private on Windows.
    folder.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        draft = folder / path.name
        yield draft
        part = folder / "part"
        shutil.copyfile(draft, part)
        shutil.copymode(target, part)
        part.replace(target)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
