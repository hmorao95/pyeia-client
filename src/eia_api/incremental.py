"""This module handles incremental updates: which rows are the same observation, and replacing a file (no HTTP)."""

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
    _snake,  # For the tidy names of facets
)

if TYPE_CHECKING:
    from collections.abc import Collection, Generator  # For argument types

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
    tell observations apart, and the whole key is returned.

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
    if frame.duplicated(kept).sum() > frame.duplicated(key_cols).sum():
        return key_cols
    return kept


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

    in_identity, in_key = (
        pd.Series(
            pd.MultiIndex.from_frame(key_strings(stored, cols)).isin(
                pd.MultiIndex.from_frame(key_strings(fresh, cols))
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
