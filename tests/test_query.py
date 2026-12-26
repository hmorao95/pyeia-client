"""This module tests :mod:`eia_api.query`: the bounds of a query and its facet filters."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For date objects as bounds
from typing import TYPE_CHECKING, Any  # For type hints

import numpy as np  # For numpy dates and arrays
import pandas as pd  # For timestamps, periods and columns
import pytest  # For parametrised cases

from eia_api import query  # For the functions under test

if TYPE_CHECKING:
    from collections.abc import Iterable  # For the facet values


@pytest.mark.parametrize(
    "value",
    [
        *("2026", "2026-01", "2026-Q1", "2026-01-15", "2026-01-15T03"),
        *("2026-01-15T03-05", "2026-01-15T03:00", "2026-q1"),
    ],
)
def test_forms_of_eia_are_sent_as_they_are(value: str) -> None:
    """This function checks that a period written as EIA does is not touched."""
    assert query._period_bound(value, "start") == value


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("", None),
        (2026, "2026"),
        # The year first, or a day above 12: one reading.
        ("2026/01/15", "2026-01-15"),
        ("2026-1-5", "2026-01-05"),
        ("20260115", "2026-01-15"),
        ("15/01/2026", "2026-01-15"),
        ("30/11/2026", "2026-11-30"),
        ("11/30/2026", "2026-11-30"),
        ("01/15/2026", "2026-01-15"),
        ("15.1.2026", "2026-01-15"),
        # The day and the month are the same number.
        ("11/11/2026", "2026-11-11"),
        ("1/2026", "2026-01"),
        ("202601", "2026-01"),
        ("2026/1", "2026-01"),
        ("2026Q1", "2026-Q1"),
        ("Q1 2026", "2026-Q1"),
        ("1Q2026", "2026-Q1"),
        ("15 Jan 2026", "2026-01-15"),
        ("January 2026", "2026-01"),
        (dt.date(2026, 1, 15), "2026-01-15"),
        (dt.datetime(2026, 1, 15, 3), "2026-01-15T03"),  # ruff: ignore[call-datetime-without-tzinfo] - EIA's hours have no zone
        (pd.Timestamp("2026-01-15"), "2026-01-15"),
        (pd.Timestamp("2026-01-15 03:00", tz="America/New_York"), "2026-01-15T08"),
        (pd.Period("2026-01"), "2026-01"),
        (pd.Period("2026Q1"), "2026-Q1"),
        (np.datetime64("2026-01-15"), "2026-01-15"),
    ],
)
def test_bounds_with_one_reading_are_rewritten(
    value: object, expected: str | None
) -> None:
    """This function checks that another spelling, or a date object, reaches EIA in its form."""
    assert query._period_bound(value, "start") == expected


@pytest.mark.parametrize(
    "value",
    [
        # Two readings: 1 November or 11 January, the first quarter or a year.
        *("01/11/2026", "1.11.2026", "01/11/26", "26-01-15"),
        # Not a period of EIA's, or not a date at all.
        *("2026-W03", "yesterday", "31/02/2026", "202613", "maybe 2026"),
        # The command line reads 2026.10 as the number 2026.1.
        *(2026.1, float("nan"), pd.NaT, "2026.1"),
        # An hour that is not whole.
        "2026-01-15 03:30",
    ],
)
def test_bounds_with_two_readings_are_refused(value: object) -> None:
    """This function checks that a bound EIA could misread is refused by name."""
    with pytest.raises(ValueError, match="Cannot tell which period end="):
        query._period_bound(value, "end")


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2026", "2025"),
        ("2026-02", "2026-01"),
        ("2026-Q2", "2026-03-31"),
        ("2026-01-16", "2026-01-15T05"),
        ("15/01/2026", "2026-01-14"),
    ],
)
def test_a_start_after_the_end_is_refused(start: str, end: str) -> None:
    """This function checks bounds between which no period lies, also in different forms."""
    with pytest.raises(ValueError, match="is after end="):
        query._refuse_reversed(start, end)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (None, "2020"),
        ("2020", None),
        ("2026", "2026"),
        ("2026-06", "2026"),
        ("2026", "2026-01"),
        ("2026-Q1", "2026-02"),
        ("2026-03", "2026-Q1"),
        ("2026-01-15T05-05", "2026-01-15"),
    ],
)
def test_a_start_before_the_end_goes_on(start: str | None, end: str | None) -> None:
    """This function checks that a shorter form counts as the whole of its period."""
    query._refuse_reversed(start, end)


@pytest.mark.parametrize(
    "values",
    [
        ("CO", "TX"),
        dict.fromkeys(["CO", "TX"]),
        np.array(["CO", "TX"]),
        pd.Series(["CO", "TX"]),
        (state for state in ("CO", "TX")),
    ],
    ids=["tuple", "keys", "array", "column", "generator"],
)
def test_facet_values_of_every_kind(values: Iterable[str]) -> None:
    """This function checks that several facet values may come in any iterable."""
    facets: dict[str, Any] = {"stateid": values, "plantid": 3}
    assert query._facet_lists(facets) == {"stateid": ["CO", "TX"], "plantid": ["3"]}


def test_facet_values_in_a_set() -> None:
    """This function checks a set, whose order is not fixed."""
    assert sorted(query._facet_lists({"stateid": {"CO", "TX"}})["stateid"]) == [
        "CO",
        "TX",
    ]
