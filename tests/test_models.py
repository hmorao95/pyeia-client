"""This module tests :mod:`eia_api.models`."""

from __future__ import annotations  # For postponed evaluation of annotations

from eia_api import Route  # For the route record


def test_route_str() -> None:
    """This function checks that ``Route`` renders as ``id — name``."""
    assert (
        str(Route("retail-sales", "Retail sales", "x")) == "retail-sales — Retail sales"
    )
