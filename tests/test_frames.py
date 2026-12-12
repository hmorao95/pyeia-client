"""Tests for :mod:`eia_api.frames`: snake-case names and the tidy shape."""

from __future__ import annotations

import pandas as pd

from eia_api import frames


def test_snake_case_names() -> None:
    """API column names become snake_case dimension names."""
    assert frames._snake("stateDescription") == "state_description"
    assert frames._snake("area-name") == "area_name"
    assert frames._snake("stateid") == "stateid"


def test_to_tidy_uses_lone_units_column() -> None:
    """Routes with a single ``units`` column take the unit from it."""
    raw = pd.DataFrame(
        {
            "date": pd.to_datetime(["2020-01-02"]),
            "period": ["2020-01-02"],
            "series": ["RWTC"],
            "value": [61.0],
            "units": ["$/bbl"],
        }
    )
    tidy = frames._to_tidy(raw, ["value"])
    assert list(tidy.columns) == ["date", "series", "variable", "value", "unit"]
    assert tidy["unit"].tolist() == ["$/bbl"]


def test_to_tidy_blank_unit_is_na() -> None:
    """An empty unit string is reported as missing."""
    raw = pd.DataFrame(
        {
            "date": pd.to_datetime(["2020-01-01"]),
            "x": ["a"],
            "v": ["1"],
            "v-units": [""],
        }
    )
    assert frames._to_tidy(raw, ["v"])["unit"].isna().all()
