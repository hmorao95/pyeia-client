"""Tests for :mod:`eia_api` itself: the versions and the public names."""

from __future__ import annotations

from pathlib import Path

import eia_api


def _file_version(path: Path, pattern: str) -> str:
    """Return the first version captured by ``pattern`` in ``path``."""
    import re

    match = re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
    assert match is not None, f"no version found in {path}"
    return match.group(1)


def test_pyproject_and_citation_versions_agree() -> None:
    """The pyproject.toml and CITATION.cff versions must stay in lockstep."""
    root = Path(__file__).resolve().parents[1]
    pyproject = _file_version(root / "pyproject.toml", r'^version = "([^"]+)"')
    citation = _file_version(root / "CITATION.cff", r'^version:\s*"?([^"\s]+)"?')
    assert pyproject == citation


def test_package_version() -> None:
    """``eia_api.__version__`` is the version in pyproject.toml."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    assert eia_api.__version__ == pyproject.split('version = "', 1)[1].split('"', 1)[0]


def test_public_names() -> None:
    """Every exported name is importable from the package."""
    assert sorted(eia_api.__all__) == ["AsyncEIA", "EIA", "RATE_LIMIT", "Route", "main"]
    for name in eia_api.__all__:
        assert hasattr(eia_api, name)
