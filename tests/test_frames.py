"""This module tests :mod:`eia_api.frames`: snake-case names and the tidy shape."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For building the test frames
import pytest  # For parametrised cases

from eia_api import frames  # For the snake-case and tidy helpers


def test_snake_case_names() -> None:
    """This function checks that API column names become snake_case dimension names."""
    assert frames._snake("stateDescription") == "state_description"
    assert frames._snake("area-name") == "area_name"
    assert frames._snake("stateid") == "stateid"


def test_to_tidy_uses_lone_units_column() -> None:
    """This function checks that routes with a single ``units`` column take the unit from it."""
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


@pytest.mark.parametrize("name", ["unit", "Unit"])
def test_to_tidy_uses_lone_unit_column(name: str) -> None:
    """This function checks that a single ``unit`` column gives the unit and is no dimension."""
    raw = pd.DataFrame(
        {
            "date": pd.to_datetime(["2030-01-01"]),
            "period": ["2030"],
            "seriesId": ["made_up"],
            "seriesName": ["Made-up price"],
            "value": [27.1],
            name: ["2022 $/MMBtu"],
        }
    )
    tidy = frames._to_tidy(raw, ["value"])
    dims = ["series_id", "series_id_name", "variable"]
    assert list(tidy.columns) == ["date", *dims, "value", "unit"]
    assert tidy["unit"].tolist() == ["2022 $/MMBtu"]


def test_to_tidy_prefers_the_measures_own_unit() -> None:
    """This function checks that ``<measure>-units`` wins over a shared ``unit`` column."""
    raw = pd.DataFrame(
        {
            "date": pd.to_datetime(["2020-01-01"]),
            "price": [1.0],
            "price-units": ["$"],
            "sales": [2.0],
            "unit": ["MWh"],
        }
    )
    tidy = frames._to_tidy(raw, ["price", "sales"])
    assert dict(zip(tidy["variable"], tidy["unit"], strict=True)) == {
        "price": "$",
        "sales": "MWh",
    }


def test_to_tidy_keeps_a_labelled_unit_as_a_dimension() -> None:
    """This function checks that where ``unit`` is a facet its code stays a dimension, so each unit keeps its own key."""
    raw = pd.DataFrame(
        {
            "date": pd.to_datetime(["2020-01-01", "2020-01-01"]),
            "period": ["2020", "2020"],
            "productId": ["26", "26"],
            "productName": ["Dry gas", "Dry gas"],
            "unit": ["BCF", "TJ"],
            "unitName": ["billion cubic feet", "terajoules"],
            "value": ["10", "11"],
        }
    )
    tidy = frames._to_tidy(raw, ["value"])
    dims = ["product_id", "product_id_name", "unit_id", "variable"]
    assert list(tidy.columns) == ["date", *dims, "value", "unit"]
    assert tidy["unit_id"].tolist() == ["BCF", "TJ"]
    assert tidy["unit"].tolist() == ["billion cubic feet", "terajoules"]


def test_to_tidy_blank_unit_is_na() -> None:
    """This function checks that an empty unit string is reported as missing."""
    raw = pd.DataFrame(
        {
            "date": pd.to_datetime(["2020-01-01"]),
            "x": ["a"],
            "v": ["1"],
            "v-units": [""],
        }
    )
    assert frames._to_tidy(raw, ["v"])["unit"].isna().all()
