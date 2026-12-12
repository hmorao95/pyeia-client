"""Tests for :mod:`eia_api.incremental`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from eia_api import incremental

if TYPE_CHECKING:
    from pathlib import Path


def test_has_content(tmp_path: Path) -> None:
    """Only an existing file with more than whitespace has content."""
    path = tmp_path / "stored.csv"
    assert not incremental._has_content(path)
    path.write_text("  \n", encoding="utf-8")
    assert not incremental._has_content(path)
    path.write_text("date,value\n", encoding="utf-8")
    assert incremental._has_content(path)
