"""This module tests :mod:`eia_api` itself: the versions and the public names."""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For the pyproject.toml and CITATION.cff paths

import eia_api  # For the version and the public names


def _file_version(path: Path, pattern: str) -> str:
    """This function returns the first version captured by ``pattern`` in ``path``."""
    import re  # For capturing the version strings

    match = re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
    assert match is not None, f"no version found in {path}"
    return match.group(1)


def test_pyproject_and_citation_versions_agree() -> None:
    """This function checks that the pyproject.toml and CITATION.cff versions agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = _file_version(root / "pyproject.toml", r'^version = "([^"]+)"')
    citation = _file_version(root / "CITATION.cff", r'^version:\s*"?([^"\s]+)"?')
    assert pyproject == citation


def test_package_version() -> None:
    """This function checks that ``eia_api.__version__`` is the version in pyproject.toml."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    assert eia_api.__version__ == pyproject.split('version = "', 1)[1].split('"', 1)[0]


def test_public_names() -> None:
    """This function checks that every exported name is importable from the package."""
    assert sorted(eia_api.__all__) == ["AsyncEIA", "EIA", "RATE_LIMIT", "Route", "main"]
    for name in eia_api.__all__:
        assert hasattr(eia_api, name)
