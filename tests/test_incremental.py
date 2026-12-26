"""This module tests :mod:`eia_api.incremental`: updates of stored files and the comparison with stored rows."""

from __future__ import annotations  # For postponed evaluation of annotations

import logging  # For the levels of the captured records
import os  # For telling Windows from other systems
import stat  # For the mode of a file
import subprocess  # ruff: ignore[suspicious-subprocess-import] - For reading the access rights of a file on Windows
from pathlib import Path  # For the temporary paths and the refused folder
from typing import TYPE_CHECKING, Any  # For type hints

import pandas as pd  # For reading the stored files back
import pytest  # For parametrised cases and temporary replacements

from eia_api import (
    EIA,  # For the client that updates the files
    incremental,  # For the content check and the draft
)
from tests.fakes import (
    _INTERNATIONAL_FACETS,  # For the facets of the international route
    _SPOT_FACETS,  # For the facets of the spot-price route
    _Dataset,  # For a route whose answer changes
    _international,  # For a row of the international route
    _spot,  # For a row of the spot-price route
)

if TYPE_CHECKING:
    from collections.abc import Callable  # For the fixture's type

_ROUTE = "some/route"


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch) -> Callable[[_Dataset], EIA]:
    """This function returns a function that gives a client of one synthetic dataset."""

    def _serve(dataset: _Dataset) -> EIA:
        eia = EIA(api_key="test-key")
        monkeypatch.setattr(eia, "_request", dataset)
        return eia

    return _serve


def _stored(path: Path) -> pd.DataFrame:
    """This function reads a stored file as text."""
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def test_has_content(tmp_path: Path) -> None:
    """This function checks that only an existing file with more than whitespace has content."""
    path = tmp_path / "stored.csv"
    assert not incremental._has_content(path)
    path.write_text("  \n", encoding="utf-8")
    assert not incremental._has_content(path)
    path.write_text("date,value\n", encoding="utf-8")
    assert incremental._has_content(path)


# --------------------------------------------------------------------------- #
# Which rows are the same observation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("tidy", [False, True])
@pytest.mark.parametrize(
    ("before", "after"),
    [
        # A figure arrives, and the flag "not available" goes.
        (
            {"value": None, "dataFlagId": "2", "dataFlagDescription": "Not available"},
            {"value": "7.5"},
        ),
        # EIA corrects the name of the unit.
        ({"value": "7.5", "unitName": "1000 barrels per day"}, {"value": "7.5"}),
    ],
)
def test_update_replaces_a_row_whose_flag_or_unit_name_changed(
    serve: Callable[[_Dataset], EIA],
    tmp_path: Path,
    before: dict[str, Any],
    after: dict[str, Any],
    tidy: bool,
) -> None:
    """This function checks that a changed flag or unit name does not leave two rows of a year."""
    dataset = _Dataset(_INTERNATIONAL_FACETS)
    eia, path = serve(dataset), tmp_path / "out.csv"
    dataset.rows = [_international("2021", "5"), _international("2022", **before)]
    eia.update_csv(path, _ROUTE, tidy=tidy)
    dataset.rows = [_international("2021", "5"), _international("2022", **after)]
    changes = eia.update_csv(path, _ROUTE, tidy=tidy)
    stored = _stored(path)
    assert stored["date"].tolist() == ["2021-01-01", "2022-01-01"]
    assert stored["value"].astype(float).tolist() == [5, 7.5]
    # The tidy shape names the unit beside the value, where its spelling alone is
    # no revision.
    respelled = before["value"] == after["value"]
    assert changes["value"].tolist() == ([] if tidy and respelled else [7.5])
    # A third run has nothing to do.
    first = path.read_bytes()
    assert eia.update_csv(path, _ROUTE, tidy=tidy).empty
    assert path.read_bytes() == first


@pytest.mark.parametrize("tidy", [False, True])
def test_update_repairs_a_file_that_holds_both_rows(
    serve: Callable[[_Dataset], EIA],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    tidy: bool,
) -> None:
    """This function checks that of two stored rows of a year the current one stays, once it is fetched."""
    flagged = {"dataFlagId": "2", "dataFlagDescription": "Not available"}
    dataset = _Dataset(_INTERNATIONAL_FACETS)
    eia, path = serve(dataset), tmp_path / "out.csv"
    # What earlier versions left behind: 2021 and 2022 with and without a flag.
    both = [
        _international("2020", "4"),
        _international("2021", None, **flagged),
        _international("2021", "5"),
        _international("2022", None, **flagged),
        _international("2022", "6"),
    ]
    dataset.rows = both
    eia.get_data(_ROUTE, tidy=tidy).to_csv(path, index=False)
    dataset.rows = [_international("2022", "6")]
    with caplog.at_level(logging.WARNING, logger="eia_api"):
        eia.update_csv(path, _ROUTE, start="2022", tidy=tidy)
    # 2021 was not fetched, so both of its rows stay, and a warning says so.
    assert sorted(_stored(path)["date"].str[:4]) == ["2020", "2021", "2021", "2022"]
    assert "holds 1 rows of an observation" in caplog.text
    caplog.clear()
    dataset.rows = [both[0], both[2], both[4]]
    with caplog.at_level(logging.WARNING, logger="eia_api"):
        eia.update_csv(path, _ROUTE, tidy=tidy)
    stored = _stored(path)
    assert stored["date"].str[:4].tolist() == ["2020", "2021", "2022"]
    assert stored["value"].astype(float).tolist() == [4, 5, 6]
    assert not caplog.text


@pytest.mark.parametrize("tidy", [False, True])
def test_update_replaces_a_row_with_a_respelled_shared_unit(
    serve: Callable[[_Dataset], EIA], tmp_path: Path, tidy: bool
) -> None:
    """This function checks that a unit column that is no facet does not make a second row."""
    dataset = _Dataset(_SPOT_FACETS)
    eia, path = serve(dataset), tmp_path / "out.csv"
    dataset.rows = [_spot("2024-01-02", "70"), _spot("2024-01-03", "71")]
    eia.update_csv(path, _ROUTE, tidy=tidy)
    dataset.rows = [_spot("2024-01-03", "71", units="$/bbl")]
    eia.update_csv(path, _ROUTE, start="2024-01-03", tidy=tidy)
    stored = _stored(path)
    assert stored["date"].tolist() == ["2024-01-02", "2024-01-03"]
    if not tidy:
        assert stored["units"].tolist() == ["$/BBL", "$/bbl"]


def test_update_replaces_a_row_with_a_respelled_description(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks that a description after its code does not make a second row."""
    dataset = _Dataset(["plantid", "energy_source_code"], ("capacity",))
    eia, path = serve(dataset), tmp_path / "out.csv"
    row = {
        "period": "2024-01",
        "plantid": "3",
        "energy_source_code": "NG",
        "energy-source-desc": "Natural gas",
        "capacity": "10",
        "capacity-units": "MW",
    }
    dataset.rows = [row]
    eia.update_csv(path, _ROUTE)
    dataset.rows = [{**row, "energy-source-desc": "Natural Gas"}]
    eia.update_csv(path, _ROUTE)
    assert _stored(path)["energy-source-desc"].tolist() == ["Natural Gas"]


@pytest.mark.parametrize("tidy", [False, True])
@pytest.mark.parametrize(
    "facets", [_INTERNATIONAL_FACETS, _INTERNATIONAL_FACETS[:-1]], ids=["facet", "none"]
)
def test_update_keeps_rows_that_only_the_unit_tells_apart(
    serve: Callable[[_Dataset], EIA],
    tmp_path: Path,
    facets: list[str],
    tidy: bool,
) -> None:
    """This function checks that the same emissions in Btu and in tonnes stay two observations."""
    dataset = _Dataset(facets)
    eia, path = serve(dataset), tmp_path / "out.csv"
    btu = {"unitName": "billion Btu", "unit": "BBTU"}
    tonnes = {"unitName": "million tonnes carbon dioxide", "unit": "MMTCD"}
    dataset.rows = [
        _international("2021", "900", **btu),
        _international("2021", "60", **tonnes),
    ]
    eia.update_csv(path, _ROUTE, tidy=tidy)
    dataset.rows = [
        _international("2021", "901", **btu),
        _international("2021", "61", **tonnes),
    ]
    eia.update_csv(path, _ROUTE, tidy=tidy)
    assert sorted(_stored(path)["value"].astype(float)) == [61, 901]


def test_update_keeps_rows_that_only_a_plain_unit_tells_apart(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks that a unit that is no facet counts where one answer needs it."""
    dataset = _Dataset(_SPOT_FACETS)
    eia, path = serve(dataset), tmp_path / "out.csv"
    dataset.rows = [_spot("2024", "70"), _spot("2024", "2", units="$/GAL")]
    eia.update_csv(path, _ROUTE)
    dataset.rows = [_spot("2024", "71"), _spot("2024", "2", units="$/GAL")]
    eia.update_csv(path, _ROUTE)
    assert sorted(_stored(path)["value"].astype(float)) == [2, 71]


def test_update_drops_the_flag_where_the_unit_name_tells_rows_apart(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks that a flag stays out of the key although the unit name is needed in it."""
    dataset = _Dataset(_INTERNATIONAL_FACETS[:-1])
    eia, path = serve(dataset), tmp_path / "out.csv"
    btu, tonnes = {"unitName": "Btu", "unit": None}, {"unitName": "t", "unit": None}
    dataset.rows = [
        _international("2021", None, dataFlagId="2", **btu),
        _international("2021", "60", **tonnes),
    ]
    eia.update_csv(path, _ROUTE)
    dataset.rows = [
        _international("2021", "900", **btu),
        _international("2021", "60", **tonnes),
    ]
    eia.update_csv(path, _ROUTE)
    assert sorted(_stored(path)["value"].astype(float)) == [60, 900]


def test_update_replaces_no_row_of_a_code_spelled_as_a_decimal(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks that a flag going from code ``12.0`` leaves the row of code ``12``."""
    dataset = _Dataset(["code", "dataFlagId"])
    eia, path = serve(dataset), tmp_path / "out.csv"
    row = {"period": "2023", "code": "12", "value": "1", "dataFlagId": "2"}
    dataset.rows = [row, {**row, "code": "12.0", "value": "2"}]
    eia.update_csv(path, _ROUTE)
    dataset.rows = [{**row, "code": "12.0", "value": "3", "dataFlagId": None}]
    eia.update_csv(path, _ROUTE)
    assert _stored(path)[["code", "value"]].to_numpy().tolist() == [
        ["12", "1"],
        ["12.0", "3"],
    ]


def test_new_observations_without_revisions_ignores_a_changed_flag(
    serve: Callable[[_Dataset], EIA],
) -> None:
    """This function checks that a stored year is no new observation when its flag goes."""
    dataset = _Dataset(_INTERNATIONAL_FACETS)
    eia = serve(dataset)
    dataset.rows = [_international("2021", None, dataFlagId="2")]
    stored = eia.get_data(_ROUTE)
    dataset.rows = [_international("2021", "5"), _international("2022", "6")]
    every = eia.new_observations(stored, _ROUTE)
    assert every["value"].tolist() == [5, 6]
    new = eia.new_observations(stored, _ROUTE, include_revisions=False)
    assert new["value"].tolist() == [6]


# --------------------------------------------------------------------------- #
# Which frequency the stored rows have
# --------------------------------------------------------------------------- #
_DAYS = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]
_FRIDAYS = ["2024-01-05", "2024-01-12", "2024-01-19", "2024-01-26"]


def _spots(periods: list[str], start: int = 70) -> list[dict[str, Any]]:
    """This function returns a spot-price row for each period, with rising values."""
    return [_spot(p, str(start + i)) for i, p in enumerate(periods)]


@pytest.mark.parametrize("tidy", [False, True])
@pytest.mark.parametrize("default", ["weekly", None])
def test_update_without_the_frequency_of_the_file_is_refused(
    serve: Callable[[_Dataset], EIA],
    tmp_path: Path,
    default: str | None,
    tidy: bool,
) -> None:
    """This function checks that weekly means do not replace the Friday prices of a daily file."""
    dataset = _Dataset(_SPOT_FACETS, default_frequency=default)
    dataset.by_frequency["daily"] = _spots(_DAYS)
    dataset.rows = _spots(_FRIDAYS, 50)
    eia, path = serve(dataset), tmp_path / "wti.csv"
    eia.update_csv(path, _ROUTE, frequency="daily", tidy=tidy)
    first = path.read_bytes()
    with pytest.raises(ValueError, match="frequency='daily'") as caught:
        eia.update_csv(path, _ROUTE, tidy=tidy)
    assert str(path) in str(caught.value)
    assert "weekly" in str(caught.value)
    assert path.read_bytes() == first
    with pytest.raises(ValueError, match="frequency='daily'"):
        eia.new_observations(path, _ROUTE, tidy=tidy)
    # The way out goes on.
    assert eia.update_csv(path, _ROUTE, frequency="daily", tidy=tidy).empty


def test_update_of_a_weekly_file_with_daily_rows_is_refused(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks the opposite order: daily prices do not go into a weekly file."""
    dataset = _Dataset(_SPOT_FACETS, default_frequency="weekly")
    dataset.by_frequency["daily"] = _spots(_DAYS)
    dataset.rows = _spots(_FRIDAYS, 50)
    eia, path = serve(dataset), tmp_path / "wti.csv"
    eia.update_csv(path, _ROUTE)
    with pytest.raises(ValueError, match="frequency='weekly'"):
        eia.update_csv(path, _ROUTE, frequency="daily")
    assert eia.update_csv(path, _ROUTE, frequency="weekly").empty


@pytest.mark.parametrize(
    ("stored", "fetched"),
    [
        ([f"2023-{m:02}" for m in range(1, 13)], ["2022", "2023"]),
        ([f"2023-{m:02}" for m in range(1, 13)], ["2023-Q1", "2023-Q2", "2023-Q3"]),
        (["2020", "2021", "2022", "2023"], ["2023-01", "2023-02", "2023-03"]),
    ],
)
def test_tidy_update_with_another_frequency_is_refused(
    serve: Callable[[_Dataset], EIA],
    tmp_path: Path,
    stored: list[str],
    fetched: list[str],
) -> None:
    """This function checks the tidy shape, where a year and its January have the same date."""
    dataset = _Dataset(_SPOT_FACETS)
    eia, path = serve(dataset), tmp_path / "wti.csv"
    dataset.rows = _spots(stored)
    eia.update_csv(path, _ROUTE, tidy=True)
    first = path.read_bytes()
    dataset.rows = _spots(fetched, 10)
    with pytest.raises(ValueError, match="in a file of their own"):
        eia.update_csv(path, _ROUTE, tidy=True)
    assert path.read_bytes() == first


def test_default_shape_keeps_frequencies_with_different_labels_apart(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks that months and years, whose labels differ, still share a file."""
    dataset = _Dataset(_SPOT_FACETS)
    eia, path = serve(dataset), tmp_path / "wti.csv"
    dataset.rows = _spots(["2023-01", "2023-02", "2023-03"])
    eia.update_csv(path, _ROUTE)
    dataset.rows = _spots(["2023"], 10)
    eia.update_csv(path, _ROUTE)
    assert _stored(path)["period"].tolist() == ["2023", "2023-01", "2023-02", "2023-03"]


@pytest.mark.parametrize("tidy", [False, True])
@pytest.mark.parametrize(
    ("stored", "fetched", "default"),
    [
        # One new period, as in most scheduled runs.
        (_FRIDAYS[:3], _FRIDAYS[3:], "weekly"),
        # Daily data over a holiday, and a run after a long break.
        (_DAYS, ["2024-01-09", "2024-01-16"], "daily"),
        (_DAYS[:1], ["2024-06-03", "2024-06-04"], None),
        # A series with gaps: a company that imports in some months only.
        (["2023-01", "2023-04", "2023-12"], ["2023-11", "2023-12"], "monthly"),
        # Months with figures at the end of each quarter only.
        (
            ["2023-03", "2023-06", "2023-09", "2023-12"],
            ["2024-01", "2024-02"],
            "monthly",
        ),
        # The metadata name a default that is no frequency.
        (["2023-01", "2023-02", "2023-03"], ["2023-03", "2023-04"], "frequency"),
        # February, and years of 365 and 366 days.
        (["2023-02", "2023-03", "2023-04"], ["2023-04", "2023-05"], "monthly"),
        (["2020", "2021", "2022"], ["2022", "2023"], "annual"),
        (["2023-Q1", "2023-Q2"], ["2023-Q3"], "quarterly"),
        (["2024-01-02T01", "2024-01-02T02"], ["2024-01-02T05"], "hourly"),
    ],
)
def test_ordinary_updates_go_on_without_a_frequency(
    serve: Callable[[_Dataset], EIA],
    tmp_path: Path,
    stored: list[str],
    fetched: list[str],
    default: str | None,
    tidy: bool,
) -> None:
    """This function checks that a file always updated without a frequency is not refused."""
    dataset = _Dataset(_SPOT_FACETS, default_frequency=default)
    eia, path = serve(dataset), tmp_path / "wti.csv"
    dataset.rows = _spots(stored)
    eia.update_csv(path, _ROUTE, tidy=tidy)
    dataset.rows = _spots(fetched, 10)
    eia.update_csv(path, _ROUTE, tidy=tidy)
    assert len(_stored(path)) == len({*stored, *fetched})


@pytest.mark.parametrize("tidy", [False, True])
@pytest.mark.parametrize(
    ("stored", "fetched", "offered"),
    [
        # A week that ends a day later because of a holiday.
        (["2023-12-26", "2024-01-01"], ["2024-01-08"], ("weekly", "monthly")),
        (
            ["2023-12-05", "2023-12-12", "2023-12-19", "2023-12-26"],
            ["2023-12-26", "2024-01-01"],
            ("weekly", "monthly"),
        ),
        # Monthly figures that begin with one month a year.
        (
            ["2012-01", "2013-01", "2014-01", "2015-01"],
            ["2015-01", "2015-02", "2015-03"],
            ("monthly",),
        ),
        # Hours of a series that reports now and then.
        (
            ["2024-01-02T01-05", "2024-01-02T02-05"],
            ["2024-01-05T01-05", "2024-01-07T01-05"],
            ("local-hourly", "hourly"),
        ),
    ],
)
def test_only_frequencies_that_the_route_offers_count(
    serve: Callable[[_Dataset], EIA],
    tmp_path: Path,
    stored: list[str],
    fetched: list[str],
    offered: tuple[str, ...],
    tidy: bool,
) -> None:
    """This function checks that uneven dates are not taken for a frequency that the route lacks."""
    dataset = _Dataset(_SPOT_FACETS, default_frequency=offered[0], frequencies=offered)
    eia, path = serve(dataset), tmp_path / "wti.csv"
    dataset.rows = _spots(stored)
    eia.update_csv(path, _ROUTE, tidy=tidy, frequency=offered[0])
    dataset.rows = _spots(fetched, 10)
    eia.update_csv(path, _ROUTE, tidy=tidy, frequency=offered[0])
    assert len(_stored(path)) == len({*stored, *fetched})


@pytest.mark.parametrize(
    ("stored", "fetched"),
    [
        # A company that imported in the first month of four quarters.
        (["2023-01", "2023-04", "2023-07", "2023-10"], ["2023-10", "2023-11"]),
        # One new month where the metadata name another default.
        (["2023-10", "2023-11", "2023-12"], ["2024-01"]),
    ],
)
def test_the_label_of_a_month_shows_its_frequency(
    serve: Callable[[_Dataset], EIA],
    tmp_path: Path,
    stored: list[str],
    fetched: list[str],
) -> None:
    """This function checks that months are not taken for quarters or years in the default shape."""
    offered = ("annual", "quarterly", "monthly")
    dataset = _Dataset(_SPOT_FACETS, default_frequency="annual", frequencies=offered)
    eia, path = serve(dataset), tmp_path / "imports.csv"
    dataset.rows = _spots(stored)
    eia.update_csv(path, _ROUTE)
    dataset.rows = _spots(fetched, 10)
    eia.update_csv(path, _ROUTE)
    assert len(_stored(path)) == len({*stored, *fetched})


# --------------------------------------------------------------------------- #
# Comparison with stored rows
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("include_revisions", [True, False])
def test_new_observations_returns_rows_of_an_added_column(
    serve: Callable[[_Dataset], EIA], include_revisions: bool
) -> None:
    """This function checks that figures of a column that the stored data lack are new."""
    dataset = _Dataset(["stateid"], ("price", "sales"))
    row = {"stateid": "CO", "price-units": "$", "sales-units": "MWh"}
    dataset.rows = [
        {"period": "2023", **row, "price": "10", "sales": "5"},
        {"period": "2024", **row, "price": "11", "sales": None},
    ]
    eia = serve(dataset)
    stored = eia.get_data(_ROUTE, ["price", "sales"])[["period", "stateid", "price"]]
    new = eia.new_observations(
        stored, _ROUTE, ["price", "sales"], include_revisions=include_revisions
    )
    # 2024 has no sales yet, so there is nothing to add to it.
    assert new["period"].tolist() == ["2023"]
    assert new["sales"].tolist() == [5]
    assert list(new.columns) == list(eia.get_data(_ROUTE, ["price", "sales"]).columns)


def test_new_observations_accepts_stored_keys_alone(
    serve: Callable[[_Dataset], EIA],
) -> None:
    """This function checks that a list of stored keys, without any figures, still works."""
    dataset = _Dataset(_SPOT_FACETS)
    dataset.rows = _spots(["2023", "2024"])
    eia = serve(dataset)
    keys = eia.get_data(_ROUTE)[["period", "duoarea", "series", "units"]].head(1)
    assert eia.new_observations(keys, _ROUTE)["period"].tolist() == ["2024"]


def test_new_observations_compares_a_store_with_other_names_by_its_keys(
    serve: Callable[[_Dataset], EIA],
) -> None:
    """This function checks that figures stored under the caller's own name are not all new each time."""
    dataset = _Dataset(_SPOT_FACETS)
    dataset.rows = _spots(["2023", "2024"])
    eia = serve(dataset)
    stored = eia.get_data(_ROUTE).rename(columns={"value": "wti"}).head(1)
    assert eia.new_observations(stored, _ROUTE)["period"].tolist() == ["2024"]


def test_new_observations_tells_the_code_na_from_a_missing_one(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks that a stored code ``NA`` is not mixed up with a missing code."""
    dataset = _Dataset(["code"])
    dataset.rows = [
        {"period": "2023", "code": "NA", "value": "1"},
        {"period": "2023", "code": None, "value": "2"},
    ]
    eia, path = serve(dataset), tmp_path / "out.csv"
    eia.update_csv(path, _ROUTE)
    assert eia.new_observations(path, _ROUTE).empty
    assert eia.new_observations(eia.get_data(_ROUTE), _ROUTE).empty


@pytest.mark.parametrize("options", [{}, {"keep_default_na": False, "na_values": [""]}])
def test_new_observations_reads_the_label_na_from_a_plain_frame(
    serve: Callable[[_Dataset], EIA], tmp_path: Path, options: dict[str, Any]
) -> None:
    """This function checks that the area name ``NA``, missing after ``read_csv``, is no revision."""
    dataset = _Dataset(_SPOT_FACETS)
    dataset.rows = _spots(["2024-01-02", "2024-01-03"])
    eia, path = serve(dataset), tmp_path / "wti.csv"
    eia.update_csv(path, _ROUTE)
    assert eia.new_observations(path, _ROUTE).empty
    stored = pd.read_csv(path, **options)
    assert eia.new_observations(stored, _ROUTE).empty
    dataset.rows = _spots(["2024-01-02", "2024-01-03"], 71)
    new = eia.new_observations(stored, _ROUTE)
    assert new["area-name"].tolist() == ["NA", "NA"]


# --------------------------------------------------------------------------- #
# Replacing a file
# --------------------------------------------------------------------------- #
@pytest.fixture
def respelled(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> tuple[EIA, _Dataset, Path]:
    """This function returns a stored file and an answer that respells its unit."""
    dataset = _Dataset(_SPOT_FACETS)
    eia, path = serve(dataset), tmp_path / "wti.csv"
    dataset.rows = _spots(["2024-01-02", "2024-01-03"])
    eia.update_csv(path, _ROUTE)
    dataset.rows = [_spot("2024-01-03", "71", units="$/bbl")]
    return eia, dataset, path


def _rights(path: Path) -> list[str]:
    """This function lists the access rights that Windows reports for a file."""
    done = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed command
        ["icacls", str(path)],  # ruff: ignore[start-process-with-partial-path] - a system tool
        capture_output=True,
        check=True,
    )
    text = done.stdout.decode(errors="replace").replace(path.name, "")
    return [line.split()[-1] for line in text.splitlines() if ":(" in line]


def test_replaced_file_keeps_the_rights_of_an_ordinary_one(
    respelled: tuple[EIA, _Dataset, Path],
) -> None:
    """This function checks the mode, or on Windows that the file is open to the same accounts."""
    eia, _, path = respelled
    # Two files made in the ordinary way, as by a copy or another program.
    text = path.read_bytes()
    path.unlink()
    plain = path.with_name("plain.csv")
    for file in (path, plain):
        file.write_bytes(text)
    if os.name != "nt":
        path.chmod(0o640)
    eia.update_csv(path, _ROUTE)
    assert "$/bbl" in path.read_text(encoding="utf-8")
    if os.name == "nt":
        assert _rights(plain)
        assert _rights(path) == _rights(plain)
    else:
        assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert sorted(p.name for p in path.parent.iterdir()) == ["plain.csv", "wti.csv"]


def test_replacing_goes_through_a_link(respelled: tuple[EIA, _Dataset, Path]) -> None:
    """This function checks that a symbolic link still points to the file afterwards."""
    eia, _, path = respelled
    folder = path.parent / "links"
    folder.mkdir()
    link = folder / "link.csv"
    try:
        link.symlink_to(path)
    except OSError:
        pytest.skip("links may not be made here")
    eia.update_csv(link, _ROUTE)
    assert link.is_symlink()
    assert "$/bbl" in path.read_text(encoding="utf-8")
    assert [p.name for p in folder.iterdir()] == ["link.csv"]


def test_replacing_refuses_a_read_only_file(
    respelled: tuple[EIA, _Dataset, Path],
) -> None:
    """This function checks that a read-only file is refused by name and stays as it was."""
    eia, _, path = respelled
    before = path.read_bytes()
    path.chmod(0o444)
    try:
        if os.access(path, os.W_OK):
            pytest.skip("this account may write to read-only files")
        with pytest.raises(PermissionError, match=r"wti\.csv"):
            eia.update_csv(path, _ROUTE)
    finally:
        path.chmod(0o644)
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["wti.csv"]


def test_a_failed_replacement_leaves_the_file_alone(
    respelled: tuple[EIA, _Dataset, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks a folder that may not be made and a move that is refused."""
    eia, _, path = respelled
    before = path.read_bytes()

    def _refuse(*_args: object, **_kwargs: object) -> None:
        msg = "refused"
        raise PermissionError(msg)

    move = Path.replace

    def _refuse_last(self: Path, target: Path) -> Path:
        # The last move only: wrapkit may move files too when it writes the draft.
        if self.name == "part":
            _refuse()
        return move(self, target)

    for name, refusal in (("mkdir", _refuse), ("replace", _refuse_last)):
        with monkeypatch.context() as patch:
            patch.setattr(Path, name, refusal)
            with pytest.raises(PermissionError, match="refused"):
                eia.update_csv(path, _ROUTE)
        assert path.read_bytes() == before
        assert [p.name for p in path.parent.iterdir()] == ["wti.csv"]


def test_a_compressed_file_is_replaced_compressed(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks that a ``.csv.gz`` file is read and written in its compression."""
    dataset = _Dataset(_SPOT_FACETS)
    eia, path = serve(dataset), tmp_path / "wti.csv.gz"
    dataset.rows = _spots(["2024-01-02"])
    eia.update_csv(path, _ROUTE)
    if path.read_bytes()[:2] != b"\x1f\x8b":
        pytest.skip("this wrapkit writes plain text under every name")
    dataset.rows = [_spot("2024-01-02", "70", units="$/bbl")]
    eia.update_csv(path, _ROUTE)
    assert path.read_bytes()[:2] == b"\x1f\x8b"
    assert _stored(path)["units"].tolist() == ["$/bbl"]


# --------------------------------------------------------------------------- #
# Columns of text and the code of a generating unit
# --------------------------------------------------------------------------- #
_PLANT_FACETS = ["stateid", "plantid", "generatorid", "unit"]
_PLANT_COLUMNS = ("county", "latitude", "nameplate-capacity-mw", "operating-year-month")


def _generator(period: str, **changes: str | None) -> dict[str, Any]:
    """This function returns a row as the generator inventory sends it, with ``changes``."""
    return {
        "period": period,
        "stateid": "AL",
        "stateName": "Alabama",
        "plantid": "3",
        "plantName": "Made-up plant",
        "generatorid": "1",
        "unit": "CC1",
        "county": "Mobile",
        "latitude": "31.0069",
        "nameplate-capacity-mw": "170.1",
        "nameplate-capacity-mw-units": "MW",
        "operating-year-month": "2001-05",
        **changes,
    }


def test_update_fills_the_text_that_earlier_versions_lost(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks a file whose columns of text are empty, as version 0.8.0 wrote them."""
    dataset = _Dataset(_PLANT_FACETS, _PLANT_COLUMNS)
    dataset.rows = [_generator("2024-01"), _generator("2024-02")]
    eia, path = serve(dataset), tmp_path / "plants.csv"
    old = eia.get_data(_ROUTE)
    old["county"] = old["operating-year-month"] = float("nan")
    old.to_csv(path, index=False)
    dataset.rows = [_generator("2024-02"), _generator("2024-03")]
    changes = eia.update_csv(path, _ROUTE, start="2024-02")
    assert changes["period"].tolist() == ["2024-02", "2024-03"]
    stored = _stored(path)
    # January was not fetched and stays as it was.
    assert stored["county"].tolist() == ["", "Mobile", "Mobile"]
    assert stored["operating-year-month"].tolist() == ["", "2001-05", "2001-05"]
    assert stored["nameplate-capacity-mw"].tolist() == ["170.1"] * 3


def test_update_keeps_stored_text_when_the_answer_has_none(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks that text stays although the fetched rows hold only missing cells."""
    dataset = _Dataset(_PLANT_FACETS, _PLANT_COLUMNS)
    dataset.rows = [_generator("2024-01")]
    eia, path = serve(dataset), tmp_path / "plants.csv"
    eia.update_csv(path, _ROUTE)
    dataset.rows = [_generator("2024-02", county=None)]
    eia.update_csv(path, _ROUTE)
    assert _stored(path)["county"].tolist() == ["Mobile", ""]


def test_tidy_update_goes_on_with_a_file_without_the_unit_code(
    serve: Callable[[_Dataset], EIA], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks a tidy file of version 0.8.0, which held the code as a unit of latitude."""
    dataset = _Dataset(_PLANT_FACETS, _PLANT_COLUMNS)
    dataset.rows = [_generator("2024-01"), _generator("2024-02")]
    eia, path = serve(dataset), tmp_path / "plants.csv"
    columns = ["latitude", "nameplate-capacity-mw"]
    old = eia.get_data(_ROUTE, columns, tidy=True).drop(columns="unit_id")
    old["unit"] = old["unit"].fillna("CC1")
    old.to_csv(path, index=False)
    dataset.rows = [_generator("2024-02"), _generator("2024-03")]
    eia.update_csv(path, _ROUTE, columns, tidy=True)
    stored = _stored(path)
    assert "unit_id" not in stored
    assert "goes on without them" in caplog.text
    units = stored.pivot_table(
        index="date", columns="variable", values="unit", aggfunc="first"
    )
    # Only the month that was not fetched keeps the wrong unit.
    assert units["latitude"].tolist() == ["CC1", "", ""]
    assert units["nameplate-capacity-mw"].tolist() == ["MW"] * 3
    dataset.rows = [_generator("2024-03"), _generator("2024-04")]
    new = eia.new_observations(path, _ROUTE, columns, tidy=True)
    assert new["date"].dt.month.tolist() == [4, 4]


def test_tidy_file_holds_the_unit_code(
    serve: Callable[[_Dataset], EIA], tmp_path: Path
) -> None:
    """This function checks that a new tidy file holds the unit code as a dimension."""
    dataset = _Dataset(_PLANT_FACETS, _PLANT_COLUMNS)
    dataset.rows = [_generator("2024-01"), _generator("2024-01", unit="CC2")]
    eia, path = serve(dataset), tmp_path / "plants.csv"
    eia.update_csv(path, _ROUTE, "latitude", tidy=True)
    assert sorted(_stored(path)["unit_id"]) == ["CC1", "CC2"]
    assert _stored(path)["unit"].tolist() == ["", ""]
    assert eia.update_csv(path, _ROUTE, "latitude", tidy=True).empty
