"""
This module provides fakes shared by the tests: a synthetic in-memory EIA API.

It mimics the real EIA route/metadata/data envelope and is fed to the client
either by monkeypatching :meth:`EIA._request` (the single HTTP choke point) or
by stubbing the ``requests.Session`` used underneath it.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import TYPE_CHECKING, Any  # For type hints

from eia_api import client as client_module  # For the async client class

if TYPE_CHECKING:
    from collections.abc import Callable  # For the request function type

    import pandas as pd  # For the DataFrame type
    import pytest  # For the monkeypatch type


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #

# Three monthly retail-price rows for one state/sector, as the API returns them
# (all values are strings). Used to exercise parsing, export and pagination.
_ROWS: list[dict[str, Any]] = [
    {
        "period": "2020-01",
        "stateid": "CO",
        "sectorid": "RES",
        "price": "11.0",
        "price-units": "cents/kWh",
    },
    {
        "period": "2020-02",
        "stateid": "CO",
        "sectorid": "RES",
        "price": "12.0",
        "price-units": "cents/kWh",
    },
    {
        "period": "2020-03",
        "stateid": "CO",
        "sectorid": "RES",
        "price": "13.0",
        "price-units": "cents/kWh",
    },
]


def _fake_request(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
    """This function returns a canned ``response`` object for each mocked endpoint."""
    lookup = dict(params)  # offset/length appear once, so a dict is enough here
    if not endpoint:
        return {
            "id": "",
            "routes": [
                {
                    "id": "electricity",
                    "name": "Electricity",
                    "description": "Power data",
                }
            ],
        }
    if endpoint == "electricity":
        return {
            "id": "electricity",
            "routes": [
                {
                    "id": "retail-sales",
                    "name": "Retail sales",
                    "description": "Retail electricity sales",
                }
            ],
        }
    if endpoint == "electricity/retail-sales":
        return {
            "id": "retail-sales",
            "routes": [],
            "frequency": [{"id": "monthly", "description": "Monthly"}],
            "facets": [
                {"id": "stateid", "description": "State"},
                {"id": "sectorid", "description": "Sector"},
            ],
            "data": {
                "price": {"alias": "Average retail price", "units": "cents/kWh"},
                "revenue": {"alias": "Revenue", "units": "million dollars"},
            },
            "startPeriod": "2001-01",
            "endPeriod": "2020-03",
        }
    if endpoint == "electricity/retail-sales/data":
        offset = int(lookup.get("offset", "0"))
        length = int(lookup.get("length", "5000"))
        return {
            "total": str(len(_ROWS)),
            "frequency": "monthly",
            "data": _ROWS[offset : offset + length],
        }
    if endpoint == "electricity/retail-sales/facet/stateid":
        return {
            "facets": [
                {"id": "CO", "name": "Colorado"},
                {"id": "CA", "name": "California"},
            ]
        }
    # A petroleum/natural-gas price route: the metadata maps the single "value"
    # column to an empty list rather than an {alias, units} dict.
    if endpoint == "petroleum/pri/spt":
        return {
            "id": "spt",
            "routes": [],
            "frequency": [{"id": "daily", "description": "Daily"}],
            "facets": [{"id": "series", "description": "Series"}],
            "data": {"value": []},
            "startPeriod": "1986-01-02",
            "endPeriod": "2020-03-15",
        }
    if endpoint == "petroleum/pri/spt/data":
        rows = [
            {
                "period": "2020-01-02",
                "series": "RWTC",
                "value": "61.18",
                "value-units": "$/bbl",
            },
            {
                "period": "2020-01-03",
                "series": "RWTC",
                "value": "63.05",
                "value-units": "$/bbl",
            },
        ]
        offset = int(lookup.get("offset", "0"))
        length = int(lookup.get("length", "5000"))
        return {
            "total": str(len(rows)),
            "frequency": "daily",
            "data": rows[offset : offset + length],
        }
    msg = f"unexpected endpoint {endpoint!r}"
    raise AssertionError(msg)


class _FakeResponse:
    """This class is a minimal stand-in for a :class:`requests.Response`."""

    # Read by the client's debug log line after each request.
    status_code = 200

    def __init__(self, payload: dict[str, Any]) -> None:
        """This method stores the canned JSON ``payload``."""
        self._payload = payload

    def json(self) -> dict[str, Any]:
        """This method returns the canned payload."""
        return self._payload

    def raise_for_status(self) -> None:
        """This method does nothing; canned responses are always considered successful."""


_ROUTE = "electricity/retail-sales"


def _async_client(monkeypatch: pytest.MonkeyPatch) -> client_module.AsyncEIA:
    """This function returns an AsyncEIA whose ``_request`` is the offline synthetic API."""
    eia = client_module.AsyncEIA(api_key="test-key")

    async def _areq(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        return _fake_request(endpoint, list(params))

    monkeypatch.setattr(eia, "_request", _areq)
    return eia


_MULTI = "electricity/state-profiles"

# Two measures per row, facet label columns after each id, a measure with no
# "-units" companion ("customers") and a non-numeric cell ("(s)"). Rows are
# deliberately out of order so the tidy sort is exercised.
_MULTI_ROWS: list[dict[str, Any]] = [
    {
        "period": "2021",
        "stateid": "TX",
        "stateDescription": "Texas",
        "sectorid": "RES",
        "sectorName": "residential",
        "price": "12.5",
        "price-units": "cents/kWh",
        "sales": "(s)",
        "sales-units": "MWh",
        "customers": "100",
    },
    {
        "period": "2020",
        "stateid": "TX",
        "stateDescription": "Texas",
        "sectorid": "RES",
        "sectorName": "residential",
        "price": "12.0",
        "price-units": "cents/kWh",
        "sales": "5.0",
        "sales-units": "MWh",
        "customers": "90",
    },
    {
        "period": "2020",
        "stateid": "CO",
        "stateDescription": "Colorado",
        "sectorid": "RES",
        "sectorName": "residential",
        "price": "11.0",
        "price-units": "cents/kWh",
        "sales": "3.0",
        "sales-units": "MWh",
        "customers": "50",
    },
]

# Numeric-looking facet ids: a CSV round-trip would turn "3" into 3 and "01"
# into 1, so the incremental helpers must compare keys as strings.
_PLANT_ROUTE = "electricity/facility-fuel"
_PLANT_ROWS: list[dict[str, Any]] = [
    {"period": "2020-01", "plantid": "3", "gen": "1.5", "gen-units": "MWh"},
    {"period": "2020-01", "plantid": "01", "gen": "2.5", "gen-units": "MWh"},
]

# A local-hourly route spanning a DST fall-back: 01:00 occurs twice, at offsets
# -04 and -05.
_LOCAL_HOURLY_ROUTE = "electricity/rto/region-data"
_LOCAL_HOURLY_ROWS: list[dict[str, Any]] = [
    {"period": p, "respondent": "PJM", "gen": g, "gen-units": "MWh"}
    for p, g in [
        ("2024-11-03T00-04", "1.0"),
        ("2024-11-03T01-04", "2.0"),
        ("2024-11-03T01-05", "3.0"),
        ("2024-11-03T02-05", "4.0"),
    ]
]

# Value columns of the extra synthetic routes (served as their metadata).
_EXTRA_MEASURES = {"price", "sales", "customers", "gen"}


def _tidy_request(
    rows: dict[str, list[dict[str, Any]]],
) -> Callable[[str, list[tuple[str, str]]], dict[str, Any]]:
    """This function extends the synthetic API with extra data routes serving ``rows``."""

    def _request(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        route = endpoint.removesuffix("/data")
        if route in rows and endpoint.endswith("/data"):
            data = rows[route]
            return {"total": str(len(data)), "data": list(data)}
        if route in rows:
            columns = {c for r in rows[route] for c in r} & _EXTRA_MEASURES
            return {"routes": [], "data": {c: {"alias": c} for c in sorted(columns)}}
        return _fake_request(endpoint, params)

    return _request


def _assert_tidy_dtypes(frame: pd.DataFrame, dims: list[str]) -> None:
    """This function checks the exact tidy columns, their order and dtypes."""
    assert list(frame.columns) == ["date", *dims, "value", "unit"]
    assert frame["date"].dtype == "datetime64[ns]"
    for col in dims:
        assert frame[col].dtype == "string", col
    assert frame["value"].dtype == "float64"
    assert frame["unit"].dtype == "string"


class _Dataset:
    """
    This class is one dataset route of the synthetic API, whose answer a test can change.

    Put in place of ``EIA._request``. ``rows`` are the rows of an answer without
    a ``frequency``; ``by_frequency`` holds those of each named one.
    """

    def __init__(
        self,
        facets: list[str],
        measures: tuple[str, ...] = (),
        default_frequency: str | None = None,
        frequencies: tuple[str, ...] = (),
    ) -> None:
        """This method sets the metadata; without ``measures`` the route has one ``value`` column."""
        self.meta: dict[str, Any] = {
            "facets": [{"id": f} for f in facets],
            "data": {m: {"alias": m} for m in measures} or {"value": []},
        }
        if default_frequency is not None:
            self.meta["defaultFrequency"] = default_frequency
        if frequencies:
            self.meta["frequency"] = [{"id": f} for f in frequencies]
        self.rows: list[dict[str, Any]] = []
        self.by_frequency: dict[str, list[dict[str, Any]]] = {}
        self.queries: list[list[tuple[str, str]]] = []

    def __call__(self, endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        """This method answers a metadata or a data request, a page at a time."""
        if not endpoint.endswith("/data"):
            return self.meta
        self.queries.append(list(params))
        asked = dict(params)
        rows = self.by_frequency.get(asked.get("frequency", ""), self.rows)
        first = int(asked["offset"])
        page = rows[first : first + int(asked["length"])]
        return {"total": str(len(rows)), "data": page}

    async def later(
        self, endpoint: str, params: list[tuple[str, str]]
    ) -> dict[str, Any]:
        """This method is the same for ``AsyncEIA._request``."""
        return self(endpoint, params)


def _international(
    period: str, value: str | None, **changes: str | None
) -> dict[str, Any]:
    """This function returns a row as the ``international`` route sends it, with ``changes``."""
    return {
        "period": period,
        "productId": "57",
        "productName": "Crude oil including lease condensate",
        "activityId": "1",
        "activityName": "Production",
        "countryRegionId": "AAA",
        "countryRegionName": "Made-up country",
        "countryRegionTypeId": "c",
        "countryRegionTypeName": "Country",
        "dataFlagId": None,
        "dataFlagDescription": None,
        "unitName": "thousand barrels per day",
        "value": value,
        "unit": "TBPD",
        **changes,
    }


_INTERNATIONAL_FACETS = [
    "productId",
    "activityId",
    "countryRegionId",
    "countryRegionTypeId",
    "dataFlagId",
    "unit",
]


def _spot(period: str, value: str, **changes: str | None) -> dict[str, Any]:
    """This function returns a row as the ``petroleum/pri/spt`` route sends it, with ``changes``."""
    return {
        "period": period,
        "duoarea": "YCUOK",
        "area-name": "NA",
        "series": "RWTC",
        "series-description": "Spot price (Dollars per Barrel)",
        "value": value,
        "units": "$/BBL",
        **changes,
    }


_SPOT_FACETS = ["duoarea", "series"]
