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


# --------------------------------------------------------------------------- #
# Numbers and text
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "mark", ["NA", "W", "--", "Q", "(s)", "", " ", "-", None, "nm"]
)
def test_figures_with_a_mark_for_a_missing_one_are_numbers(mark: str | None) -> None:
    """This function checks a column without a unit, whose cells hold a number or EIA's marks."""
    rows = [{"period": "2024-01", "latitude": c} for c in ("31.5", mark, "32")]
    frame = frames._rows_to_frame(rows, ["latitude"])
    assert frame["latitude"].dtype == "float64"
    assert frame["latitude"].isna().tolist() == [False, True, False]


@pytest.mark.parametrize(
    "column", [{"price-units": "$"}, {"value": "x"}], ids=["own unit", "value"]
)
def test_a_column_with_a_unit_holds_numbers_whatever_its_cells(
    column: dict[str, str],
) -> None:
    """This function checks that an unknown mark does not turn figures into text."""
    name = "price" if "price-units" in column else "value"
    rows = [{"period": "2024-01", **column, name: c} for c in ("31.5", "see note 3")]
    frame = frames._rows_to_frame(rows, [name])
    assert frame[name].dtype == "float64"
    assert frame[name].isna().tolist() == [False, True]


@pytest.mark.parametrize(
    "cells",
    [
        ["2001-05", "1963-07", None],
        ["Mobile", "Tuscaloosa", "NA"],
        # A company called by a number, beside others.
        ["3M", "88", "NA"],
    ],
)
def test_text_is_kept_as_sent(cells: list[str | None]) -> None:
    """This function checks that dates, counties and companies are not turned into missing numbers."""
    rows = [{"period": "2024-01", "note": c} for c in cells]
    frame = frames._rows_to_frame(rows, ["note"])
    assert frame["note"].fillna("none").tolist() == [c or "none" for c in cells]


def test_tidy_warns_of_columns_of_text(caplog: pytest.LogCaptureFixture) -> None:
    """This function checks that the tidy shape keeps the rows of a text column and says so."""
    rows = [{"period": "2024-01", "plantid": "3", "county": "Mobile", "latitude": "31"}]
    raw = frames._rows_to_frame(rows, ["county", "latitude"])
    tidy = frames._to_tidy(raw, ["county", "latitude"])
    assert tidy["variable"].tolist() == ["county", "latitude"]
    assert tidy["value"].dtype == "float64"
    assert tidy["value"].isna().tolist() == [True, False]
    assert "the rows of county have no value" in caplog.text


def test_to_tidy_keeps_a_unit_code_as_a_dimension() -> None:
    """This function checks that a facet ``unit`` without a label is no unit of measurement."""
    raw = pd.DataFrame(
        {
            "date": pd.to_datetime(["2024-01-01"]),
            "period": ["2024-01"],
            "plantid": ["3"],
            "unit": ["CC1"],
            "latitude": [31.0],
            "capacity": [170.1],
            "capacity-units": ["MW"],
        }
    )
    tidy = frames._to_tidy(raw, ["latitude", "capacity"], ["plantid", "unit"])
    assert list(tidy.columns) == [
        *("date", "plantid", "unit_id", "variable", "value", "unit"),
    ]
    assert tidy["unit_id"].tolist() == ["CC1", "CC1"]
    units = dict(zip(tidy["variable"], tidy["unit"].fillna("none"), strict=True))
    assert units == {"capacity": "MW", "latitude": "none"}
