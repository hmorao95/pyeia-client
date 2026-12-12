"""Tests for :mod:`eia_api.models`."""

from __future__ import annotations

from eia_api import Route


def test_route_str() -> None:
    """``Route`` renders as ``id — name``."""
    assert (
        str(Route("retail-sales", "Retail sales", "x")) == "retail-sales — Retail sales"
    )
