"""This module tests :mod:`eia_api.incremental`."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING  # For imports needed only by the type checker

from eia_api import incremental  # For the content check

if TYPE_CHECKING:
    from pathlib import Path  # For the temporary path type


def test_has_content(tmp_path: Path) -> None:
    """This function checks that only an existing file with more than whitespace has content."""
    path = tmp_path / "stored.csv"
    assert not incremental._has_content(path)
    path.write_text("  \n", encoding="utf-8")
    assert not incremental._has_content(path)
    path.write_text("date,value\n", encoding="utf-8")
    assert incremental._has_content(path)
