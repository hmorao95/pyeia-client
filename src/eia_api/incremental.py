"""This module handles incremental CSV updates: telling a stored extract with content from an empty one (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For imports needed only by the type checker

if TYPE_CHECKING:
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
