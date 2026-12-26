"""
This module tests :mod:`eia_api.client`, never on the network.

A synthetic in-memory API is fed to the clients by monkeypatching
:meth:`EIA._request` or by stubbing the HTTP session underneath it.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import asyncio  # For running the async client
import json  # For the bodies of made-up answers
import logging  # For log levels
import operator  # For sorting the tied rows by key
import sys  # For hiding polars from the import system
import time  # For the real clock the fake replaces
from pathlib import Path  # For the temporary output paths
from typing import Any  # For type hints

import httpx  # For the async client, its responses and transports
import pandas as pd  # For building and reading back DataFrames
import pytest  # For fixtures, monkeypatching and raises
import requests  # For sessions, prepared requests and errors
from wrapkit.http import RateLimitError  # For the error a too-fast rate raises
from wrapkit.incremental import SchemaChangeError  # For the shape-change error

import eia_api  # For the package-level rate limit
from eia_api import EIA  # For the sync client
from eia_api import client as client_module  # For the async client and module constants
from tests import fakes  # For extending the synthetic API
from tests.fakes import (
    _LOCAL_HOURLY_ROUTE,  # For the local-hourly route
    _LOCAL_HOURLY_ROWS,  # For the local-hourly rows
    _MULTI,  # For the multi-measure route
    _MULTI_ROWS,  # For the multi-measure rows
    _PLANT_ROUTE,  # For the power-plant route
    _ROUTE,  # For the test route
    _assert_tidy_dtypes,  # For checking the tidy dtypes
    _async_client,  # For an async client on the synthetic API
    _fake_request,  # For the synthetic API
    _FakeResponse,  # For canned responses
    _tidy_request,  # For serving made-up rows on a route
)


def test_normalize_route_strips_slashes_and_data() -> None:
    """This function checks that surrounding slashes and a trailing /data are removed."""
    assert (
        EIA._normalize_route("/electricity/retail-sales/data/")
        == "electricity/retail-sales"
    )
    assert EIA._normalize_route("electricity") == "electricity"


def test_parse_period_handles_all_frequencies() -> None:
    """This function checks that Year, month, quarter, date and hour labels parse to period starts."""
    out = EIA._parse_period(
        pd.Series(["2020", "2020-03", "2020-Q2", "2020-03-15", "2020-03-15T05"])
    )
    assert out.iloc[0] == pd.Timestamp("2020-01-01")
    assert out.iloc[1] == pd.Timestamp("2020-03-01")
    assert out.iloc[2] == pd.Timestamp("2020-04-01")  # Q2 -> April
    assert out.iloc[3] == pd.Timestamp("2020-03-15")
    assert out.iloc[4] == pd.Timestamp("2020-03-15 05:00:00")


def test_parse_period_local_hourly_converts_to_utc() -> None:
    """This function checks that Local-hourly labels with an offset parse to naive UTC, DST hours apart."""
    out = EIA._parse_period(
        pd.Series(
            [
                "2024-01-01T05-05",
                "2024-11-03T01-04",  # the first 01:00 of the fall-back day
                "2024-11-03T01-05",  # the repeated 01:00, an hour later
                "2024-01-01T05",  # a plain (UTC) hourly label alongside
            ]
        )
    )
    assert out.dtype == "datetime64[ns]"
    assert out.tolist() == [
        pd.Timestamp("2024-01-01 10:00"),
        pd.Timestamp("2024-11-03 05:00"),
        pd.Timestamp("2024-11-03 06:00"),
        pd.Timestamp("2024-01-01 05:00"),
    ]


def test_data_params_encodes_brackets() -> None:
    """This function checks that Data, facet, sort and pagination params use the API's bracket syntax."""
    params = EIA._data_params(
        columns=["price"],
        facets={"stateid": "CO", "sectorid": ["RES", "COM"]},
        frequency="monthly",
        start="2020-01",
        end="2020-03",
        sort=[("period", "asc")],
        offset=0,
        length=5000,
    )
    assert ("data[]", "price") in params
    assert ("facets[stateid][]", "CO") in params
    assert ("facets[sectorid][]", "RES") in params
    assert ("facets[sectorid][]", "COM") in params
    assert ("frequency", "monthly") in params
    assert ("sort[0][column]", "period") in params
    assert ("sort[0][direction]", "asc") in params
    assert ("length", "5000") in params


def test_params_without_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a missing API key raises a helpful error before any request."""
    # An empty key falls back to EIA_API_KEY, so unset it for this test.
    monkeypatch.delenv("EIA_API_KEY", raising=False)
    eia = EIA(api_key="")
    with pytest.raises(ValueError, match="No EIA API key"):
        eia._params()


def test_api_key_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that the client falls back to the EIA_API_KEY environment variable."""
    monkeypatch.setenv("EIA_API_KEY", "from-env")
    assert EIA().api_key == "from-env"


# Metadata / browsing
# --------------------------------------------------------------------------- #


def test_browse_top_level(client: EIA) -> None:
    """This function checks that browsing the root lists the child routes."""
    frame = client.browse()
    assert list(frame.columns) == ["id", "name", "description"]
    assert frame["id"].tolist() == ["electricity"]


def test_browse_leaf_is_empty(client: EIA) -> None:
    """This function checks that a dataset (leaf) route has no child routes."""
    assert client.browse("electricity/retail-sales").empty


def test_frequencies(client: EIA) -> None:
    """This function checks that the dataset's frequencies are listed."""
    assert client.frequencies("electricity/retail-sales")["id"].tolist() == ["monthly"]


def test_facets(client: EIA) -> None:
    """This function checks that the dataset's facets (filtering dimensions) are listed."""
    assert set(client.facets("electricity/retail-sales")["id"]) == {
        "stateid",
        "sectorid",
    }


def test_data_columns(client: EIA) -> None:
    """This function checks that the dataset's value columns and units are listed."""
    frame = client.data_columns("electricity/retail-sales")
    assert set(frame["id"]) == {"price", "revenue"}
    assert frame.loc[frame["id"] == "price", "units"].item() == "cents/kWh"


def test_data_columns_handles_listy_metadata(client: EIA) -> None:
    """This function checks that a column whose metadata is an empty list still lists its id, no crash."""
    frame = client.data_columns("petroleum/pri/spt")
    assert frame["id"].tolist() == ["value"]
    assert frame["alias"].tolist() == [""]
    assert frame["units"].tolist() == [""]


def test_get_data_default_data_on_listy_metadata(client: EIA) -> None:
    """This function checks that get_data(data=None) works on price routes with empty column metadata."""
    frame = client.get_data("petroleum/pri/spt")
    assert "value" in frame.columns
    assert frame["value"].dtype.kind == "f"  # coerced despite blank metadata
    assert len(frame) == 2


def test_facet_values(client: EIA) -> None:
    """This function checks that the allowed values of a facet are listed."""
    frame = client.facet_values("electricity/retail-sales", "stateid")
    assert set(frame["id"]) == {"CO", "CA"}


def test_metadata_is_memoised(client: EIA, monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that repeated metadata lookups hit the network once."""
    calls = {"n": 0}
    original = client._request

    def _counting(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        calls["n"] += 1
        return original(endpoint, params)

    monkeypatch.setattr(client, "_request", _counting)
    client.metadata("electricity/retail-sales")
    client.metadata("electricity/retail-sales")
    assert calls["n"] == 1


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #


def test_get_data_shape_and_types(client: EIA) -> None:
    """This function checks that the tidy frame has a parsed date, keeps period, and coerces values."""
    frame = client.get_data("electricity/retail-sales", data="price")
    assert list(frame.columns)[:2] == ["date", "period"]
    assert len(frame) == 3
    assert frame["price"].dtype.kind == "f"  # coerced to float
    assert frame["date"].iloc[0] == pd.Timestamp("2020-01-01")


def test_get_data_default_data_selects_all_columns(client: EIA) -> None:
    """This function checks that ``data=None`` requests every value column the dataset exposes."""
    # Only "price" exists in the fake rows, but "revenue" is also requested and
    # simply absent from the payload; the call still succeeds.
    frame = client.get_data("electricity/retail-sales")
    assert "price" in frame.columns


def test_get_data_single_string_data(client: EIA) -> None:
    """This function checks that a single value column may be passed as a plain string."""
    assert "price" in client.get_data("electricity/retail-sales", data="price").columns


def test_get_data_paginates(client: EIA, monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a page size below the total triggers multiple requests."""
    calls = {"n": 0}
    original = client._request

    def _counting(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        if endpoint.endswith("/data"):
            calls["n"] += 1
        return original(endpoint, params)

    monkeypatch.setattr(client, "_request", _counting)
    frame = client.get_data("electricity/retail-sales", data="price", length=2)
    assert len(frame) == 3  # 2 + 1 across two pages
    assert calls["n"] == 2


def test_get_data_max_rows(client: EIA) -> None:
    """This function checks that ``max_rows`` caps the number of rows returned."""
    frame = client.get_data("electricity/retail-sales", data="price", max_rows=2)
    assert len(frame) == 2


def test_get_data_bad_length_raises(client: EIA) -> None:
    """This function checks that a non-positive page size raises ``ValueError``."""
    with pytest.raises(ValueError, match="length must be a positive"):
        client.get_data("electricity/retail-sales", data="price", length=0)


def test_get_data_empty_returns_empty(
    client: EIA, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that an empty result yields an empty frame, not an error."""

    def _empty(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        if endpoint.endswith("/data"):
            return {"total": "0", "data": []}
        return _fake_request(endpoint, params)

    monkeypatch.setattr(client, "_request", _empty)
    assert client.get_data("electricity/retail-sales", data="price").empty


# Two states over three months: every period holds two rows, which tie when
# sorted on ``period`` alone.
_TIED_ROWS: list[dict[str, Any]] = [
    {"period": p, "stateid": s, "sectorid": "RES", "price": "1.0"}
    for p in ("2020-01", "2020-02", "2020-03")
    for s in ("CA", "CO")
]


def _unstable_request(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
    """
    This function serves ``_TIED_ROWS`` sorted on the requested keys only, like a database.

    Rows that tie on every requested key come back in an order that changes
    with the offset (state ascending on the first page, descending after), as
    an ``ORDER BY ... OFFSET ... LIMIT`` query may do between two requests.
    """
    if not endpoint.endswith("/data"):
        return _fake_request(endpoint, params)
    lookup = dict(params)
    offset, length = int(lookup["offset"]), int(lookup["length"])
    keys = []
    i = 0
    while f"sort[{i}][column]" in lookup:
        keys.append((lookup[f"sort[{i}][column]"], lookup[f"sort[{i}][direction]"]))
        i += 1
    # The unstable tie order first, then stable sorts on the keys, last first.
    rows = sorted(_TIED_ROWS, key=operator.itemgetter("stateid"), reverse=offset > 0)
    for column, direction in reversed(keys):
        rows.sort(key=operator.itemgetter(column), reverse=direction == "desc")
    return {"total": str(len(rows)), "data": rows[offset : offset + length]}


def test_get_data_pages_never_repeat_or_skip_tied_rows(
    client: EIA, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that rows tied on ``period`` are neither repeated nor lost between pages."""
    monkeypatch.setattr(client, "_request", _unstable_request)
    frame = client.get_data(_ROUTE, data="price", length=3)
    got = sorted(zip(frame["period"], frame["stateid"], strict=True))
    want = sorted((r["period"], r["stateid"]) for r in _TIED_ROWS)
    assert got == want


def test_async_get_data_pages_never_repeat_or_skip_tied_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that the async client pages tied rows without repeats or gaps too."""
    eia = client_module.AsyncEIA(api_key="test-key")

    async def _areq(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        return _unstable_request(endpoint, list(params))

    monkeypatch.setattr(eia, "_request", _areq)
    frame = asyncio.run(eia.get_data(_ROUTE, data="price", length=3))
    got = sorted(zip(frame["period"], frame["stateid"], strict=True))
    assert got == sorted((r["period"], r["stateid"]) for r in _TIED_ROWS)


def test_get_data_sort_appends_period_and_facets(
    client: EIA, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that the caller's sort keys come first, then period and each facet id."""
    sent: list[list[tuple[str, str]]] = []

    def _recording(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        if endpoint.endswith("/data"):
            sent.append([p for p in params if p[0].startswith("sort[")])
        return _fake_request(endpoint, params)

    monkeypatch.setattr(client, "_request", _recording)
    client.get_data(_ROUTE, data="price")
    client.get_data(_ROUTE, data="price", sort=[("stateid", "desc")])
    assert sent[0] == [
        ("sort[0][column]", "period"),
        ("sort[0][direction]", "asc"),
        ("sort[1][column]", "stateid"),
        ("sort[1][direction]", "asc"),
        ("sort[2][column]", "sectorid"),
        ("sort[2][direction]", "asc"),
    ]
    # A caller key keeps its place and direction and is not added twice.
    assert sent[1] == [
        ("sort[0][column]", "stateid"),
        ("sort[0][direction]", "desc"),
        ("sort[1][column]", "period"),
        ("sort[1][direction]", "asc"),
        ("sort[2][column]", "sectorid"),
        ("sort[2][direction]", "asc"),
    ]


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #


def test_request_raises_on_api_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a top-level ``error`` field becomes a clear RuntimeError."""
    eia = EIA(api_key="bad")
    payload = {"error": "invalid or missing api_key", "code": 403}
    monkeypatch.setattr(eia.session, "get", lambda *a, **k: _FakeResponse(payload))
    with pytest.raises(RuntimeError, match="invalid or missing api_key"):
        eia._request("electricity", eia._params())


def test_repeat_request_always_calls_the_api(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that a repeated request goes to the API again and writes nothing to disk."""
    monkeypatch.chdir(tmp_path)
    eia = EIA(api_key="k")
    payload = {"response": {"id": "electricity", "routes": []}}
    calls = {"n": 0}

    def _fake_get(*_a: Any, **_k: Any) -> _FakeResponse:
        calls["n"] += 1
        return _FakeResponse(payload)

    monkeypatch.setattr(eia.session, "get", _fake_get)
    first = eia._request("electricity", eia._params())
    second = eia._request("electricity", eia._params())  # asked again
    assert first == second
    assert calls["n"] == 2
    assert not any(tmp_path.iterdir())


def test_default_session_sends_package_user_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that a session the client creates sends the package User-Agent, not requests'."""
    eia = EIA(api_key="k")
    sent: list[str | bytes] = []

    def _fake_send(prepared: requests.PreparedRequest, **_k: Any) -> _FakeResponse:
        sent.append(prepared.headers["User-Agent"])
        return _FakeResponse({"response": {}})

    # Stub ``send`` rather than ``get`` so requests still merges the session's
    # headers into the prepared request, exactly as it would on the wire.
    monkeypatch.setattr(eia.session, "send", _fake_send)
    eia._request("electricity", eia._params())
    assert sent == [client_module._USER_AGENT]


def test_caller_session_headers_left_untouched() -> None:
    """This function checks that a caller-supplied session is used as-is: its User-Agent is not replaced."""
    session = requests.Session()
    session.headers["User-Agent"] = "my-proxy-agent/2.0"
    before = dict(session.headers)
    eia = EIA(api_key="k", session=session)
    assert eia.session is session
    assert dict(session.headers) == before


@pytest.mark.parametrize(
    ("agent", "expected"),
    [("my-proxy-agent/2.0", "my-proxy-agent/2.0"), (None, client_module._USER_AGENT)],
)
def test_user_agent_on_a_callers_session(
    monkeypatch: pytest.MonkeyPatch, agent: str | None, expected: str
) -> None:
    """This function checks that a caller's User-Agent is sent; requests' own is replaced by the package's."""
    session = requests.Session()
    if agent is not None:
        session.headers["User-Agent"] = agent
    sent: list[str | bytes] = []

    def _fake_send(prepared: requests.PreparedRequest, **_k: Any) -> _FakeResponse:
        sent.append(prepared.headers["User-Agent"])
        return _FakeResponse({"response": {}})

    monkeypatch.setattr(session, "send", _fake_send)
    eia = EIA(api_key="k", session=session)
    eia._request("electricity", eia._params())
    assert sent == [expected]


def test_repr_hides_the_key() -> None:
    """This function checks that ``repr`` says whether a key is set and shows the timeout."""
    assert (
        repr(EIA(api_key="secret-key-1234", timeout=5)) == "EIA(api_key=set, timeout=5)"
    )
    aeia = client_module.AsyncEIA(api_key="secret-key-1234")
    assert repr(aeia) == "AsyncEIA(api_key=set, timeout=60.0)"
    asyncio.run(aeia.aclose())


def test_own_session_is_closed() -> None:
    """This function checks that a session the client made is closed with it; a caller's is not."""
    closed: list[str] = []
    with EIA(api_key="k") as eia:
        eia.session.close = lambda: closed.append("own")  # type: ignore[method-assign]
    session = requests.Session()
    session.close = lambda: closed.append("caller")  # type: ignore[method-assign]
    with EIA(api_key="k", session=session):
        pass
    assert closed == ["own"]


def test_key_assigned_later_is_masked(caplog: pytest.LogCaptureFixture) -> None:
    """This function checks that a key set after construction is registered with the redaction filter."""
    eia = EIA(api_key=None)
    eia.api_key = "late-canary-key-987"
    with caplog.at_level(logging.DEBUG, logger="eia_api"):
        logging.getLogger("eia_api").debug("key %s", "late-canary-key-987")
    assert eia.api_key == "late-canary-key-987"
    assert "late-canary-key-987" not in caplog.text


# --------------------------------------------------------------------------- #
# Async client
# --------------------------------------------------------------------------- #


def test_async_api_alias() -> None:
    """This function checks that ``EIA.AsyncAPI`` is the ``AsyncEIA`` class."""
    assert EIA.AsyncAPI is client_module.AsyncEIA


def test_async_owns_client_by_default() -> None:
    """This function checks that a client created without an httpx client owns (and will close) one."""
    eia = client_module.AsyncEIA(api_key="k")
    owned = eia.session
    asyncio.run(eia.aclose())
    assert owned.is_closed


def test_async_callers_client_is_left_open() -> None:
    """This function checks that a caller's httpx client is never closed by the object."""
    client = httpx.AsyncClient()

    async def _run() -> None:
        """This function enters and leaves the context, then closes the client by hand."""
        async with client_module.AsyncEIA(api_key="k", client=client) as eia:
            assert eia.session is client
        assert not client.is_closed
        await client.aclose()

    asyncio.run(_run())


def test_async_aclose_without_client_is_noop() -> None:
    """This function checks that closing before any request was made is a harmless no-op."""
    asyncio.run(client_module.AsyncEIA(api_key="k").aclose())


def test_async_default_client_sends_package_user_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that the httpx client the object creates sends the package User-Agent too."""
    eia = client_module.AsyncEIA(api_key="k")
    sent: list[str] = []

    async def _fake_send(
        self: httpx.AsyncClient, request: httpx.Request, **_k: Any
    ) -> httpx.Response:
        """This function records the outgoing User-Agent and returns an empty envelope."""
        sent.append(request.headers["User-Agent"])
        return httpx.Response(200, json={"response": {}}, request=request)

    # Patch the class's ``send``; ``get`` still merges the client and request
    # headers into the request, as on the wire.
    monkeypatch.setattr(httpx.AsyncClient, "send", _fake_send)

    async def _run() -> None:
        """This function makes one request, then closes the client the object created."""
        await eia._request("electricity", eia._params())
        await eia.aclose()

    asyncio.run(_run())
    assert sent == [client_module._USER_AGENT]


def test_async_browse(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that async browse returns the same child-route frame as the sync client."""
    eia = _async_client(monkeypatch)
    frame = asyncio.run(eia.browse())
    assert list(frame.columns) == ["id", "name", "description"]
    assert "electricity" in frame["id"].tolist()


def test_async_get_data_matches_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that async get_data returns the same tidy frame the sync path would."""
    eia = _async_client(monkeypatch)
    frame = asyncio.run(eia.get_data("electricity/retail-sales", data="price"))
    assert list(frame.columns)[:2] == ["date", "period"]
    assert frame["price"].dtype.kind == "f"
    assert len(frame) == 3


def test_async_data_columns_handles_listy_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that async data_columns tolerates empty-list column metadata (no crash)."""
    eia = _async_client(monkeypatch)
    frame = asyncio.run(eia.data_columns("petroleum/pri/spt"))
    assert frame["id"].tolist() == ["value"]


def test_async_get_data_default_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that async get_data(data=None) resolves its columns from metadata."""
    eia = _async_client(monkeypatch)
    frame = asyncio.run(eia.get_data("petroleum/pri/spt"))
    assert "value" in frame.columns
    assert len(frame) == 2


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #


def test_to_csv(client: EIA, tmp_path: Path) -> None:
    """This function checks that ``to_csv`` writes the tidy extract to disk."""
    path = client.to_csv(
        tmp_path / "out.csv", route="electricity/retail-sales", data="price"
    )
    back = pd.read_csv(path)
    assert "price" in back.columns
    assert len(back) == 3


def test_to_excel(client: EIA, tmp_path: Path) -> None:
    """This function checks that ``to_excel`` writes an .xlsx with plain (time-free) dates."""
    path = client.to_excel(
        tmp_path / "out.xlsx", route="electricity/retail-sales", data="price"
    )
    back = pd.read_excel(path)
    assert "price" in back.columns
    first = back["date"].iloc[0]
    assert (first.hour, first.minute, first.second) == (0, 0, 0)


def test_to_parquet(client: EIA, tmp_path: Path) -> None:
    """This function checks that ``to_parquet`` writes a Parquet file that reads back intact."""
    path = client.to_parquet(
        tmp_path / "out.parquet", route="electricity/retail-sales", data="price"
    )
    back = pd.read_parquet(path)
    assert len(back) == 3


def test_to_json(client: EIA, tmp_path: Path) -> None:
    """This function checks that ``to_json`` writes a list of record objects."""
    path = client.to_json(
        tmp_path / "out.json", route="electricity/retail-sales", data="price"
    )
    back = pd.read_json(path)
    assert "price" in back.columns
    assert len(back) == 3


# --------------------------------------------------------------------------- #
# Incremental update
# --------------------------------------------------------------------------- #


def test_update_csv_first_run_writes_everything(client: EIA, tmp_path: Path) -> None:
    """This function checks that the first run writes the full extract to a fresh file."""
    path = tmp_path / "prices.csv"
    new = client.update_csv(path, route="electricity/retail-sales", data="price")
    assert path.exists()
    assert len(new) == 3
    assert len(pd.read_csv(path)) == 3


def test_update_csv_appends_only_new(client: EIA, tmp_path: Path) -> None:
    """This function checks that a later run appends only observations not already stored."""
    path = tmp_path / "prices.csv"
    seed = client.get_data("electricity/retail-sales", data="price").iloc[:1]
    seed.to_csv(path, index=False)

    new = client.update_csv(path, route="electricity/retail-sales", data="price")
    assert len(new) == 2  # the two later months
    assert len(pd.read_csv(path)) == 3


def test_update_csv_idempotent_second_run(client: EIA, tmp_path: Path) -> None:
    """This function checks that running twice appends nothing the second time."""
    path = tmp_path / "prices.csv"
    client.update_csv(path, route="electricity/retail-sales", data="price")
    new = client.update_csv(path, route="electricity/retail-sales", data="price")
    assert new.empty


def test_update_csv_overwrites_revision(client: EIA, tmp_path: Path) -> None:
    """This function checks that a stale stored value is overwritten by the freshly fetched one."""
    path = tmp_path / "prices.csv"
    stale = pd.DataFrame(
        {
            "date": ["2020-01-01"],
            "period": ["2020-01"],
            "stateid": ["CO"],
            "sectorid": ["RES"],
            "price": [999.0],
            "price-units": ["cents/kWh"],
        }
    )
    stale.to_csv(path, index=False)

    changed = client.update_csv(path, route="electricity/retail-sales", data="price")
    # The revised key is surfaced and the file now holds the true value.
    assert "2020-01" in changed["period"].astype(str).tolist()
    written = pd.read_csv(path)
    jan = written[(written["period"] == "2020-01") & (written["stateid"] == "CO")][
        "price"
    ]
    assert jan.item() == pytest.approx(11.0)
    assert len(jan) == 1


def test_new_observations_from_dataframe(client: EIA) -> None:
    """This function checks that only rows missing from the given DataFrame are returned."""
    full = client.get_data("electricity/retail-sales", data="price")
    have = full.iloc[:1]
    missing = client.new_observations(
        have, route="electricity/retail-sales", data="price"
    )
    assert len(missing) == 2


def test_new_observations_from_csv_path(client: EIA, tmp_path: Path) -> None:
    """This function checks that a long CSV path is accepted as the 'already extracted' source."""
    path = tmp_path / "have.csv"
    client.get_data("electricity/retail-sales", data="price").iloc[:1].to_csv(
        path, index=False
    )
    missing = client.new_observations(
        path, route="electricity/retail-sales", data="price"
    )
    assert len(missing) == 2


def test_new_observations_up_to_date_is_empty(client: EIA) -> None:
    """This function checks that when nothing is missing, an empty frame is returned."""
    full = client.get_data("electricity/retail-sales", data="price")
    assert client.new_observations(
        full, route="electricity/retail-sales", data="price"
    ).empty


def test_new_observations_excludes_revisions_when_disabled(client: EIA) -> None:
    """This function checks that with include_revisions=False a changed value is not returned."""
    full = client.get_data("electricity/retail-sales", data="price")
    stale = full.copy()
    stale.loc[stale.index[0], "price"] = 99999.0
    missing = client.new_observations(
        stale, route="electricity/retail-sales", data="price", include_revisions=False
    )
    assert missing.empty
    assert not client.new_observations(
        stale, route="electricity/retail-sales", data="price"
    ).empty


def test_request_logs_without_the_key(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that request and status lines are logged, and the key never is."""
    canary = "super-canary-key-123"
    eia = EIA(api_key=canary, requests_per_second=None)
    monkeypatch.setattr(
        eia.session, "get", lambda *a, **k: _FakeResponse({"response": {}})
    )
    with caplog.at_level(logging.DEBUG, logger="eia_api"):
        eia.metadata("electricity")
    assert "GET electricity" in caplog.text
    assert "HTTP 200 for electricity" in caplog.text
    assert canary not in caplog.text


def test_transport_error_masks_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a requests error, whose message quotes the URL, comes out with the key masked."""
    canary = "error-canary-key-321"
    eia = EIA(api_key=canary, requests_per_second=None)

    def _fail(*_a: Any, **_k: Any) -> None:
        """This function raises the kind of error a dead network gives, URL and key included."""
        url = f"/v2/electricity?api_key={canary}"
        msg = f"HTTPSConnectionPool(host='api.eia.gov'): Max retries exceeded with url: {url}"
        raise requests.ConnectionError(msg)

    monkeypatch.setattr(eia.session, "get", _fail)
    with pytest.raises(requests.ConnectionError) as info:
        eia._request("electricity", eia._params())
    assert canary not in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


def test_async_http_status_error_masks_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that an httpx status error, which quotes the URL, comes out with the key masked."""
    canary = "async-canary-key-654"
    eia = client_module.AsyncEIA(api_key=canary, requests_per_second=None)

    async def _fake_send(
        self: httpx.AsyncClient, request: httpx.Request, **_k: Any
    ) -> httpx.Response:
        """This function answers every request with a bare 502."""
        return httpx.Response(502, json={}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", _fake_send)

    async def _run() -> None:
        """This function makes one failing request, then closes the client."""
        try:
            await eia._request("electricity", eia._params())
        finally:
            await eia.aclose()

    with pytest.raises(httpx.HTTPError) as info:
        asyncio.run(_run())
    assert canary not in str(info.value)
    assert "api_key=***" in str(info.value)


@pytest.mark.parametrize(
    "logger_name", ["urllib3.connectionpool", "urllib3.util.retry", "httpx"]
)
def test_http_library_logs_are_redacted(
    logger_name: str, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that URLs that urllib3/httpx log with the key in the query come out masked."""
    canary = "another-canary-456"
    EIA(api_key=canary)
    with caplog.at_level(logging.DEBUG, logger=logger_name):
        logging.getLogger(logger_name).info(
            "GET https://api.eia.gov/v2/?api_key=%s", canary
        )
    assert canary not in caplog.text
    assert "api_key=***" in caplog.text


def test_get_data_logs_summary(client: EIA, caplog: pytest.LogCaptureFixture) -> None:
    """This function checks that get_data reports rows and pages at INFO, each page at DEBUG."""
    with caplog.at_level(logging.DEBUG, logger="eia_api"):
        client.get_data("electricity/retail-sales", data="price", length=2)
    assert "Fetched 3 rows from electricity/retail-sales in 2 page(s)" in caplog.text
    assert "page 2, 1 rows" in caplog.text


def test_async_get_data_logs_summary(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that the async client logs the same INFO summary as the sync one."""
    aeia = _async_client(monkeypatch)
    with caplog.at_level(logging.INFO, logger="eia_api"):
        asyncio.run(aeia.get_data("electricity/retail-sales", data="price"))
    assert "Fetched 3 rows from electricity/retail-sales" in caplog.text


def test_update_csv_refuses_another_shape(client: EIA, tmp_path: Path) -> None:
    """This function checks that switching to the tidy shape raises instead of mixing rows, leaving the file as it was."""
    path = tmp_path / "prices.csv"
    client.update_csv(path, route="electricity/retail-sales", data="price")
    written = path.read_bytes()
    with pytest.raises(SchemaChangeError, match="lack"):
        client.update_csv(
            path, route="electricity/retail-sales", data="price", tidy=True
        )
    assert path.read_bytes() == written


def test_update_csv_empty_later_fetch_keeps_the_file(
    client: EIA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that a later fetch without rows leaves the stored file as it was."""
    path = tmp_path / "prices.csv"
    client.update_csv(path, route=_ROUTE, data="price")
    written = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(fakes, "_ROWS", [])  # the API returns no rows
        assert client.update_csv(path, route=_ROUTE, data="price").empty
    assert path.read_bytes() == written


def test_update_csv_logs_each_outcome(
    client: EIA, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that update_csv logs creating, then finding nothing new."""
    path = tmp_path / "prices.csv"
    with caplog.at_level(logging.INFO, logger="eia_api"):
        client.update_csv(path, route="electricity/retail-sales", data="price")
        client.update_csv(path, route="electricity/retail-sales", data="price")
    assert f"Created {path} with 3 rows" in caplog.text
    assert f"{path} is already up to date" in caplog.text


def test_redaction_masks_registered_key_outside_urls(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """This function checks that a registered key is masked even when it is not in a query string."""
    canary = "plain-text-canary-789"
    EIA(api_key=canary)
    with caplog.at_level(logging.DEBUG, logger="eia_api"):
        logging.getLogger("eia_api").debug("oops, key was %s", canary)
    assert canary not in caplog.text
    assert "oops, key was ***" in caplog.text


def test_short_keys_are_not_registered() -> None:
    """This function checks that a tiny key is not masked as plain text, which would mangle other words."""
    EIA(api_key="k")
    assert "k" not in EIA._redact.secrets


def test_get_data_default_shape_unchanged_by_new_options(client: EIA) -> None:
    """This function checks that without the new flags the result keeps the raw API columns."""
    frame = client.get_data(_ROUTE, data="price")
    assert list(frame.columns) == [
        "date",
        "period",
        "stateid",
        "sectorid",
        "price",
        "price-units",
    ]


def test_get_data_tidy_single_measure(client: EIA) -> None:
    """This function checks that a single-measure query still carries the ``variable`` dimension."""
    frame = client.get_data(_ROUTE, data="price", tidy=True)
    _assert_tidy_dtypes(frame, ["stateid", "sectorid", "variable"])
    assert frame["variable"].unique().tolist() == ["price"]
    assert frame["value"].tolist() == [11.0, 12.0, 13.0]
    assert frame["unit"].unique().tolist() == ["cents/kWh"]
    assert frame["date"].iloc[0] == pd.Timestamp("2020-01-01")


def test_get_data_tidy_multi_measure(tclient: EIA) -> None:
    """This function checks that measures melt into ``variable``; labels become ``<facet>_name``."""
    frame = tclient.get_data(_MULTI, data=["price", "sales", "customers"], tidy=True)
    dims = ["stateid", "stateid_name", "sectorid", "sectorid_name", "variable"]
    _assert_tidy_dtypes(frame, dims)
    assert len(frame) == 3 * len(_MULTI_ROWS)
    # Sorted by the dimensions, then date, with a fresh index.
    expected = frame.sort_values([*dims, "date"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(frame, expected)
    assert frame.index.tolist() == list(range(len(frame)))
    assert frame["stateid"].iloc[0] == "CO"
    assert frame["stateid_name"].iloc[0] == "Colorado"
    # Each measure takes its unit from its own "-units" column ...
    units = frame.groupby("variable")["unit"].first()
    assert units["price"] == "cents/kWh"
    assert units["sales"] == "MWh"
    # ... and a measure without one gets <NA>.
    assert frame.loc[frame["variable"] == "customers", "unit"].isna().all()
    # A non-numeric cell becomes NaN, and its row is kept.
    sales_tx = frame[(frame["variable"] == "sales") & (frame["stateid"] == "TX")]
    assert sales_tx["value"].isna().tolist() == [False, True]


def test_get_data_tidy_empty(client: EIA, monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that an empty result still has the tidy columns and dtypes."""
    monkeypatch.setattr(client, "_request", lambda *_a: {"total": "0", "data": []})
    frame = client.get_data(_ROUTE, data="price", tidy=True)
    assert frame.empty
    _assert_tidy_dtypes(frame, ["variable"])


def test_get_data_as_polars(tclient: EIA) -> None:
    """This function checks that ``as_polars`` returns a polars frame with the same columns."""
    pl = pytest.importorskip("polars")
    pandas_frame = tclient.get_data(_MULTI, data=["price", "sales"], tidy=True)
    polars_frame = tclient.get_data(
        _MULTI, data=["price", "sales"], tidy=True, as_polars=True
    )
    assert isinstance(polars_frame, pl.DataFrame)
    assert polars_frame.columns == list(pandas_frame.columns)
    assert polars_frame.height == len(pandas_frame)
    default = tclient.get_data(_MULTI, data="price", as_polars=True)
    assert isinstance(default, pl.DataFrame)
    assert "price-units" in default.columns


def test_as_polars_missing_dependency(
    client: EIA, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that without polars installed, ``as_polars`` explains how to get it."""
    # A None entry in sys.modules makes ``import polars`` raise ImportError.
    monkeypatch.setitem(sys.modules, "polars", None)
    with pytest.raises(ImportError, match=r'pip install "pyeia-client\[polars\]"'):
        client.get_data(_ROUTE, data="price", as_polars=True)


def test_async_get_data_tidy_matches_sync(
    client: EIA, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that the async client returns the same tidy frame as the sync client."""
    eia = _async_client(monkeypatch)
    got = asyncio.run(eia.get_data(_ROUTE, data="price", tidy=True))
    want = client.get_data(_ROUTE, data="price", tidy=True)
    pd.testing.assert_frame_equal(got, want)


def test_async_get_data_as_polars(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that the async client honours ``as_polars`` too."""
    pl = pytest.importorskip("polars")
    eia = _async_client(monkeypatch)
    got = asyncio.run(eia.get_data(_ROUTE, data="price", tidy=True, as_polars=True))
    assert isinstance(got, pl.DataFrame)
    assert got.columns == ["date", "stateid", "sectorid", "variable", "value", "unit"]


def test_to_parquet_tidy_round_trip(tclient: EIA, tmp_path: Path) -> None:
    """This function checks that a tidy Parquet extract reads back equal to the frame."""
    kwargs: dict[str, Any] = {"route": _MULTI, "data": ["price", "sales"], "tidy": True}
    path = tclient.to_parquet(tmp_path / "tidy.parquet", **kwargs)
    pd.testing.assert_frame_equal(pd.read_parquet(path), tclient.get_data(**kwargs))


def test_to_parquet_default_round_trip(client: EIA, tmp_path: Path) -> None:
    """This function checks that a default-shape Parquet extract reads back equal to the frame."""
    path = client.to_parquet(tmp_path / "d.parquet", route=_ROUTE, data="price")
    pd.testing.assert_frame_equal(
        pd.read_parquet(path), client.get_data(_ROUTE, data="price")
    )


def test_update_csv_tidy_first_run_and_idempotent(tclient: EIA, tmp_path: Path) -> None:
    """This function checks that tidy update_csv writes everything once, then nothing."""
    path = tmp_path / "tidy.csv"
    first = tclient.update_csv(path, _MULTI, data=["price", "sales"], tidy=True)
    assert len(first) == 6
    assert list(pd.read_csv(path).columns) == list(first.columns)
    before = path.read_bytes()
    again = tclient.update_csv(path, _MULTI, data=["price", "sales"], tidy=True)
    assert again.empty
    assert path.read_bytes() == before  # untouched


def test_update_csv_tidy_appends_only_new(tclient: EIA, tmp_path: Path) -> None:
    """This function checks that only rows missing from the tidy CSV are added."""
    path = tmp_path / "tidy.csv"
    full = tclient.get_data(_MULTI, data=["price", "sales"], tidy=True)
    full.iloc[:4].to_csv(path, index=False)
    new = tclient.update_csv(path, _MULTI, data=["price", "sales"], tidy=True)
    assert len(new) == 2
    written = pd.read_csv(path)
    assert len(written) == 6
    # The file comes back sorted by dimensions then date.
    assert written["date"].tolist() == full["date"].dt.strftime("%Y-%m-%d").tolist()


def test_update_csv_tidy_overwrites_revision(tclient: EIA, tmp_path: Path) -> None:
    """This function checks that a revised tidy value overwrites the stored one; history is kept."""
    path = tmp_path / "tidy.csv"
    tclient.update_csv(path, _MULTI, data="price", tidy=True)
    stored = pd.read_csv(path)
    stored.loc[0, "value"] = 999.0
    # A row the fresh pull no longer has must survive the upsert.
    old = stored.iloc[[0]].assign(date="2019-01-01", value=1.0)
    pd.concat([stored, old]).to_csv(path, index=False)

    changed = tclient.update_csv(path, _MULTI, data="price", tidy=True)
    assert len(changed) == 1
    assert changed["value"].item() == pytest.approx(11.0)
    written = pd.read_csv(path)
    assert len(written) == 4
    co = written[written["stateid"] == "CO"].reset_index(drop=True)
    assert co["date"].tolist() == ["2019-01-01", "2020-01-01"]
    assert co["value"].tolist() == [1.0, 11.0]


def test_new_observations_tidy(tclient: EIA) -> None:
    """This function checks that new_observations works on a tidy in-memory extract."""
    full = tclient.get_data(_MULTI, data="price", tidy=True)
    missing = tclient.new_observations(full.iloc[1:], _MULTI, data="price", tidy=True)
    pd.testing.assert_frame_equal(missing, full.iloc[:1].reset_index(drop=True))
    assert tclient.new_observations(full, _MULTI, data="price", tidy=True).empty


@pytest.mark.parametrize("tidy", [False, True])
def test_new_observations_with_no_rows_fetched_is_empty(
    client: EIA, monkeypatch: pytest.MonkeyPatch, *, tidy: bool
) -> None:
    """This function checks that an answer without rows gives an empty frame, not an error."""
    stored = client.get_data(_ROUTE, data="price", tidy=tidy)
    monkeypatch.setattr(client, "_request", lambda *_a: {"total": "0", "data": []})
    assert client.new_observations(
        stored, _ROUTE, data="price", start="2030", tidy=tidy
    ).empty


_INTERNATIONAL = "international"
_INTERNATIONAL_ROWS: list[dict[str, Any]] = [
    {
        "period": "2020",
        "productId": "26",
        "productName": "Dry natural gas",
        "unit": unit,
        "unitName": name,
        "price": value,
    }
    for unit, name, value in (
        ("BCF", "billion cubic feet", "10"),
        ("TJ", "terajoules", "11"),
    )
]


def test_tidy_with_a_unit_facet(
    client: EIA, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that an observation in two units keeps both rows in a tidy CSV, and that async and polars agree."""
    request = _tidy_request({_INTERNATIONAL: _INTERNATIONAL_ROWS})
    monkeypatch.setattr(client, "_request", request)
    path = tmp_path / "international.csv"
    kwargs: dict[str, Any] = {"data": "price", "tidy": True}
    assert len(client.update_csv(path, _INTERNATIONAL, **kwargs)) == 2
    assert client.update_csv(path, _INTERNATIONAL, **kwargs).empty
    assert pd.read_csv(path)["unit_id"].tolist() == ["BCF", "TJ"]
    want = client.get_data(_INTERNATIONAL, **kwargs)

    async def answer(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        """This function answers an async request from the same rows."""
        return request(endpoint, params)

    eia = _async_client(monkeypatch)
    monkeypatch.setattr(eia, "_request", answer)
    got = asyncio.run(eia.get_data(_INTERNATIONAL, **kwargs))
    pd.testing.assert_frame_equal(got, want)
    pytest.importorskip("polars")
    polars_frame = client.get_data(_INTERNATIONAL, as_polars=True, **kwargs)
    assert polars_frame.columns == list(want.columns)


def test_new_observations_nan_value_is_not_a_revision(tclient: EIA) -> None:
    """This function checks that a stored NaN that is still NaN is neither new nor revised."""
    full = tclient.get_data(_MULTI, data="sales", tidy=True)
    assert full["value"].isna().any()
    assert tclient.new_observations(full, _MULTI, data="sales", tidy=True).empty


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_numeric_looking_keys_round_trip(
    tclient: EIA, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that facet ids like "01" survive the CSV round-trip; a rerun adds nothing."""
    path = tmp_path / "plants.csv"
    tclient.update_csv(path, _PLANT_ROUTE, data="gen", tidy=tidy)
    assert tclient.update_csv(path, _PLANT_ROUTE, data="gen", tidy=tidy).empty
    assert tclient.new_observations(path, _PLANT_ROUTE, data="gen", tidy=tidy).empty


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_local_hourly_keeps_both_dst_hours(
    tclient: EIA, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that the repeated DST hour is a new row, not a revision of the first one."""
    path = tmp_path / "hourly.csv"
    full = tclient.get_data(_LOCAL_HOURLY_ROUTE, data="gen", tidy=tidy)
    assert full["date"].is_unique
    # Store up to the first 01:00 (-04); the repeated 01:00 (-05) is then new.
    full.iloc[:2].to_csv(path, index=False)

    new = tclient.update_csv(path, _LOCAL_HOURLY_ROUTE, data="gen", tidy=tidy)
    assert new["date"].tolist() == [
        pd.Timestamp("2024-11-03 06:00"),
        pd.Timestamp("2024-11-03 07:00"),
    ]
    written = pd.read_csv(path)
    value = "value" if tidy else "gen"
    assert written[value].tolist() == [1.0, 2.0, 3.0, 4.0]
    assert tclient.update_csv(path, _LOCAL_HOURLY_ROUTE, data="gen", tidy=tidy).empty


# No response cache: every call goes to the API
# --------------------------------------------------------------------------- #

_CLIENT_CLASSES = [EIA, client_module.AsyncEIA]
_ClientClass = type[EIA] | type[client_module.AsyncEIA]


@pytest.mark.parametrize("cls", _CLIENT_CLASSES)
@pytest.mark.parametrize("name", ["cache_dir", "cache_ttl_hours"])
def test_cache_arguments_are_gone(cls: _ClientClass, name: str) -> None:
    """This function checks that the removed cache arguments are rejected, and the sentinel is gone."""
    kwargs: dict[str, Any] = {name: None}
    with pytest.raises(TypeError, match=name):
        cls(api_key="k", **kwargs)
    assert not hasattr(eia_api, "DEFAULT_CACHE_DIR")
    assert not hasattr(client_module, "DEFAULT_CACHE_DIR")


_PAYLOAD = {"response": {"id": "electricity", "routes": []}}


def _sync_fetch_twice(monkeypatch: pytest.MonkeyPatch, eia: EIA) -> int:
    """This function makes the same request twice through a stub session and returns the HTTP call count."""
    calls: list[int] = []

    def _fake_get(*_a: Any, **_k: Any) -> _FakeResponse:
        """This function counts the call and returns the canned envelope."""
        calls.append(1)
        return _FakeResponse(_PAYLOAD)

    monkeypatch.setattr(eia.session, "get", _fake_get)
    for _ in range(2):
        assert eia._request("electricity", eia._params()) == _PAYLOAD["response"]
    return len(calls)


def _async_fetch_twice(
    monkeypatch: pytest.MonkeyPatch, eia: client_module.AsyncEIA
) -> int:
    """This function makes the same async request twice through a stub transport and counts the sends."""
    calls: list[int] = []

    async def _fake_send(
        _self: httpx.AsyncClient, request: httpx.Request, **_k: Any
    ) -> httpx.Response:
        """This function counts the call and returns the canned envelope."""
        calls.append(1)
        return httpx.Response(200, json=_PAYLOAD, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", _fake_send)

    async def _run() -> None:
        """This function requests twice, then closes the lazily-created client."""
        for _ in range(2):
            assert (
                await eia._request("electricity", eia._params()) == _PAYLOAD["response"]
            )
        await eia.aclose()

    asyncio.run(_run())
    return len(calls)


def test_sync_repeat_calls_write_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that every sync call hits the network and nothing is written under home."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    eia = EIA(api_key="k", requests_per_second=None)
    assert _sync_fetch_twice(monkeypatch, eia) == 2
    assert not any(tmp_path.rglob("*"))


def test_async_repeat_calls_write_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that every async call hits the network and nothing is written under home."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    eia = client_module.AsyncEIA(api_key="k", requests_per_second=None)
    assert _async_fetch_twice(monkeypatch, eia) == 2
    assert not any(tmp_path.rglob("*"))


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_renamed_label_replaces_the_row(
    tclient: EIA, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a label EIA has since renamed updates the stored row, not a second one."""
    path = tmp_path / "labels.csv"
    tclient.update_csv(path, _MULTI, data="price", tidy=tidy)
    label = "stateid_name" if tidy else "stateDescription"
    stored = pd.read_csv(path)
    stored[label] = stored[label].replace("Colorado", "Colorado (old)")
    stored.to_csv(path, index=False)

    changed = tclient.update_csv(path, _MULTI, data="price", tidy=tidy)
    assert changed[label].tolist() == ["Colorado"]
    written = pd.read_csv(path)
    assert len(written) == len(stored)
    assert "Colorado (old)" not in written[label].tolist()
    # Once updated, nothing is left to report.
    assert tclient.new_observations(path, _MULTI, data="price", tidy=tidy).empty


# --------------------------------------------------------------------------- #
# Review fixes (2026-11-06)
# --------------------------------------------------------------------------- #


def test_get_data_rejects_non_mapping_facets(client: EIA) -> None:
    """This function checks that facets that are not a mapping raise a clear ValueError, not AttributeError."""
    unparsed: Any = "{stateid: [CO, TX}"  # what Fire passes on for bad --facets
    with pytest.raises(ValueError, match="facets must be a mapping"):
        client.get_data(_ROUTE, data="price", facets=unparsed)


@pytest.mark.parametrize("value", [3, 3.0, ["3", 4]])
def test_get_data_accepts_scalar_facet_values(
    tclient: EIA, monkeypatch: pytest.MonkeyPatch, value: object
) -> None:
    """This function checks that a number (as Fire parses ``{plantid: 3}``) is sent as one facet value."""
    sent: list[list[tuple[str, str]]] = []
    serve = tclient._request

    def _recording(endpoint: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        if endpoint.endswith("/data"):
            sent.append([p for p in params if p[0].startswith("facets[")])
        return serve(endpoint, params)

    monkeypatch.setattr(tclient, "_request", _recording)
    facets: Any = {"plantid": value}
    tclient.get_data(_PLANT_ROUTE, data="gen", facets=facets)
    values = value if isinstance(value, list) else [value]
    assert sent[0] == [("facets[plantid][]", str(v)) for v in values]


@pytest.mark.parametrize("tidy", [False, True])
def test_to_excel_keeps_hourly_times(
    tclient: EIA, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that hourly timestamps keep their hour in Excel instead of collapsing to days."""
    path = tclient.to_excel(
        tmp_path / "hourly.xlsx", route=_LOCAL_HOURLY_ROUTE, data="gen", tidy=tidy
    )
    back = pd.read_excel(path)
    expected = tclient.get_data(_LOCAL_HOURLY_ROUTE, data="gen", tidy=tidy)["date"]
    assert pd.to_datetime(back["date"]).tolist() == expected.tolist()
    assert back["date"].nunique() == len(_LOCAL_HOURLY_ROWS)


def test_get_data_rejects_empty_facet_list(client: EIA) -> None:
    """This function checks that an empty facet list raises instead of silently fetching every value."""
    with pytest.raises(ValueError, match="empty list"):
        client.get_data(_ROUTE, data="price", facets={"stateid": []})


def test_update_csv_empty_first_fetch_writes_nothing(
    client: EIA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that an empty first fetch leaves no file, so the next run can still fill it."""
    path = tmp_path / "prices.csv"
    with monkeypatch.context() as patch:
        patch.setattr(fakes, "_ROWS", [])  # the API returns no rows
        assert client.update_csv(path, route=_ROUTE, data="price").empty
    assert not path.exists()
    # A blank file an earlier version left behind counts as no data too.
    path.write_bytes(b"\r\n")
    assert len(client.update_csv(path, route=_ROUTE, data="price")) == 3
    assert len(pd.read_csv(path)) == 3


# --------------------------------------------------------------------------- #
# Request limit
# --------------------------------------------------------------------------- #
class _Clock:
    """This class is a fake monotonic clock whose sleeps advance it and are recorded."""

    def __init__(self) -> None:
        """This method starts at an arbitrary time with no sleeps."""
        self.t = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """
        This method returns the current fake time.

        Returns:
            float: Seconds on the fake clock.
        """
        return self.t

    def sleep(self, seconds: float) -> None:
        """
        This method records a sleep and moves the clock on, as a real sleep would.

        Args:
            seconds (float): The requested sleep.
        """
        self.sleeps.append(seconds)
        self.t += seconds

    async def asleep(self, seconds: float) -> None:
        """
        This method is the async twin of :meth:`sleep`.

        Args:
            seconds (float): The requested sleep.
        """
        self.sleep(seconds)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """
    This function replaces the clock and both sleeps with a recording fake.

    Args:
        monkeypatch (pytest.MonkeyPatch): Undoes the patches after the test.

    Returns:
        _Clock: The fake clock.
    """
    fake = _Clock()
    monkeypatch.setattr(time, "monotonic", fake.monotonic)
    monkeypatch.setattr(time, "sleep", fake.sleep)
    monkeypatch.setattr(asyncio, "sleep", fake.asleep)
    return fake


def test_rate_limit_constant() -> None:
    """This function checks that RATE_LIMIT is 2 requests per second and says it is the client's choice."""
    assert eia_api.RATE_LIMIT is client_module.RATE_LIMIT
    assert client_module.RATE_LIMIT.interval == pytest.approx(0.5)
    assert "no published limit" in client_module.RATE_LIMIT.source
    assert "eia.gov/opendata/documentation.php" in client_module.RATE_LIMIT.source


@pytest.mark.parametrize("cls", [EIA, client_module.AsyncEIA])
@pytest.mark.parametrize("rate", [None, 0])
def test_default_and_none_rate_is_the_limit(cls: type[Any], rate: float | None) -> None:
    """This function checks that the default, ``None`` and ``0`` all mean the limit's rate: never unthrottled."""
    eia = cls(api_key="k", requests_per_second=rate)
    assert eia._throttle.interval == pytest.approx(client_module.RATE_LIMIT.interval)
    assert cls(api_key="k")._throttle.interval == pytest.approx(0.5)


@pytest.mark.parametrize("cls", [EIA, client_module.AsyncEIA])
def test_faster_rate_raises(cls: type[Any]) -> None:
    """This function checks that asking for more than the limit fails when the client is built."""
    with pytest.raises(RateLimitError, match="exceeds the provider's limit"):
        cls(api_key="k", requests_per_second=9.0)


@pytest.mark.parametrize("cls", [EIA, client_module.AsyncEIA])
def test_slower_rate_is_kept(cls: type[Any]) -> None:
    """This function checks that a rate below the limit is honoured as given."""
    eia = cls(api_key="k", requests_per_second=0.25)
    assert eia._throttle.interval == pytest.approx(4.0)


def test_sync_and_async_share_one_budget(clock: _Clock) -> None:
    """This function checks that every client in the process draws on the api.eia.gov budget."""
    first = EIA(api_key="k")
    second = client_module.AsyncEIA(api_key="k")
    assert first._throttle._state is second._throttle._state
    first._throttle.wait()
    asyncio.run(second._throttle.await_turn())  # must wait for the sync request
    assert clock.sleeps == [pytest.approx(0.5)]


def test_sync_requests_are_spaced(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that Back-to-back sync requests are 0.5 s apart."""
    eia = EIA(api_key="k")
    monkeypatch.setattr(
        eia.session, "get", lambda *a, **k: _FakeResponse({"response": {}})
    )
    eia._request("electricity", eia._params())  # first call: no wait
    eia._request("electricity", eia._params())  # immediate second: must wait
    assert clock.sleeps == [pytest.approx(0.5)]


def test_repeat_requests_all_wait(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that the same request repeated goes to the API and waits its turn each time."""
    eia = EIA(api_key="k")
    monkeypatch.setattr(
        eia.session, "get", lambda *a, **k: _FakeResponse({"response": {}})
    )
    for _ in range(3):
        eia._request("electricity", eia._params())
    assert clock.sleeps == [pytest.approx(0.5), pytest.approx(0.5)]


def test_sync_paging_waits_before_every_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that every page of a paginated query (and its metadata call) is throttled."""
    eia = EIA(api_key="k")
    gets = {"n": 0}
    waits = {"n": 0}

    def _fake_get(url: str, params: list[tuple[str, str]], **_k: Any) -> _FakeResponse:
        """This function answers from the synthetic API and counts the call."""
        gets["n"] += 1
        endpoint = url.removeprefix(client_module._BASE_URL).strip("/")
        return _FakeResponse({"response": _fake_request(endpoint, params)})

    monkeypatch.setattr(eia.session, "get", _fake_get)
    monkeypatch.setattr(
        eia._throttle, "wait", lambda: waits.__setitem__("n", waits["n"] + 1)
    )
    eia.get_data(_ROUTE, data="price", length=1)
    assert gets["n"] > 2  # several pages
    assert waits["n"] == gets["n"]


class _StatusResponse(_FakeResponse):
    """This class is a canned response with a chosen status and headers."""

    def __init__(
        self, status: int, payload: dict[str, Any], headers: dict[str, str]
    ) -> None:
        """
        This method stores the status, payload and headers.

        Args:
            status (int): The HTTP status.
            payload (dict[str, Any]): The JSON body.
            headers (dict[str, str]): The response headers.
        """
        super().__init__(payload)
        self.status_code = status
        self.headers = headers


def test_sync_retry_waits_on_throttle_and_retry_after(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that a 429 is retried after its full Retry-After, and the retry is throttled."""
    eia = EIA(api_key="k")
    answers = [
        _StatusResponse(429, {}, {"Retry-After": "90"}),
        _StatusResponse(200, {"response": {"ok": 1}}, {}),
    ]
    waits = {"n": 0}
    real_wait = eia._throttle.wait

    def _counting_wait() -> None:
        """This function counts the throttle wait, then does it."""
        waits["n"] += 1
        real_wait()

    monkeypatch.setattr(eia.session, "get", lambda *a, **k: answers.pop(0))
    monkeypatch.setattr(eia._throttle, "wait", _counting_wait)
    assert eia._request("electricity", eia._params()) == {"ok": 1}
    assert waits["n"] == 2
    assert clock.sleeps == [pytest.approx(90.0)]  # not cut short


def test_sync_transport_error_is_retried_and_redacted(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that connection failures are retried; the last one is raised with the key masked."""
    canary = "SECRETKEY123"
    eia = EIA(api_key=canary)
    calls = {"n": 0}

    def _fail(*_a: Any, **_k: Any) -> _FakeResponse:
        """This function fails like a dropped connection whose message quotes the URL."""
        calls["n"] += 1
        msg = f"connection dropped for /v2/x?api_key={canary}"
        raise requests.ConnectionError(msg)

    monkeypatch.setattr(eia.session, "get", _fail)
    with pytest.raises(requests.ConnectionError) as info:
        eia._request("electricity", eia._params())
    assert calls["n"] == 5  # first attempt and four retries
    assert canary not in str(info.value)
    assert len(clock.sleeps) >= 4


def test_async_requests_and_retries_are_throttled(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that async requests are spaced, and a retried 503 waits on the throttle again."""
    eia = client_module.AsyncEIA(api_key="k")
    statuses = [503, 200, 200]
    sent = {"n": 0}

    async def _fake_send(
        self: httpx.AsyncClient, request: httpx.Request, **_k: Any
    ) -> httpx.Response:
        """This function answers with the next canned status."""
        sent["n"] += 1
        return httpx.Response(
            statuses.pop(0),
            json={"response": {}},
            headers={"Retry-After": "2"},
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", _fake_send)

    async def _run() -> None:
        """This function makes two requests, then closes the client."""
        await eia._request("electricity", eia._params())  # 503, then 200
        await eia._request("electricity", eia._params())
        await eia.aclose()

    asyncio.run(_run())
    assert sent["n"] == 3
    # Retry-After 2 s for the 503, then a 0.5 s throttle gap before request 2.
    assert clock.sleeps == [pytest.approx(2.0), pytest.approx(0.5)]


def test_async_concurrent_requests_queue(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that concurrent async requests leave the client 0.5 s apart."""
    eia = client_module.AsyncEIA(api_key="k")

    async def _fake_send(
        self: httpx.AsyncClient, request: httpx.Request, **_k: Any
    ) -> httpx.Response:
        """This function returns an empty envelope."""
        return httpx.Response(200, json={"response": {}}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", _fake_send)

    async def _run() -> None:
        """This function fires three requests at once, then closes the client."""
        await asyncio.gather(*(eia._request(r, eia._params()) for r in ("a", "b", "c")))
        await eia.aclose()

    asyncio.run(_run())
    assert clock.sleeps == [pytest.approx(0.5), pytest.approx(0.5)]


# --------------------------------------------------------------------------- #
# Facet filters, bounds, error pages and snapshots
# --------------------------------------------------------------------------- #
def _get_data(
    cls: type[Any],
    monkeypatch: pytest.MonkeyPatch,
    dataset: fakes._Dataset,
    **kwargs: Any,
) -> pd.DataFrame:
    """This function fetches ``dataset`` through either client."""
    eia = cls(api_key="test-key")
    if cls is EIA:
        monkeypatch.setattr(eia, "_request", dataset)
        frame: pd.DataFrame = eia.get_data("some/route", **kwargs)
        return frame
    monkeypatch.setattr(eia, "_request", dataset.later)
    later: pd.DataFrame = asyncio.run(eia.get_data("some/route", **kwargs))
    return later


_CLIENTS = pytest.mark.parametrize("cls", [EIA, client_module.AsyncEIA])


@_CLIENTS
def test_a_generator_filters_every_page(
    cls: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that facet values from a generator are sent with each page."""
    dataset = fakes._Dataset(["series"])
    dataset.rows = [{"period": str(y), "series": "A", "value": "1"} for y in range(5)]
    facets = {"series": (s for s in ("A", "B"))}
    frame = _get_data(cls, monkeypatch, dataset, facets=facets, length=2)
    assert len(frame) == 5
    assert len(dataset.queries) == 3
    for query in dataset.queries:
        assert [v for k, v in query if k == "facets[series][]"] == ["A", "B"]


@_CLIENTS
def test_bounds_are_sent_in_the_form_of_eia(
    cls: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that both clients rewrite or refuse the bounds of a query."""
    dataset = fakes._Dataset(["series"])
    _get_data(cls, monkeypatch, dataset, start="15/01/2026", end="2026-02")
    sent = dict(dataset.queries[0])
    assert (sent["start"], sent["end"]) == ("2026-01-15", "2026-02")
    with pytest.raises(ValueError, match="start='01/11/2026'"):
        _get_data(cls, monkeypatch, dataset, start="01/11/2026")
    assert len(dataset.queries) == 1


@_CLIENTS
def test_a_column_is_text_whichever_page_says_so(
    cls: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that a page of digits alone does not turn a column of text into numbers."""
    dataset = fakes._Dataset(["plantid"], ("company", "capacity"))
    dataset.rows = [
        {
            "period": "2024",
            "plantid": str(i),
            "company": company,
            "capacity": capacity,
            "capacity-units": "MW",
        }
        for i, (company, capacity) in enumerate(
            [("88", "1"), ("99", "2"), ("Made-up Power", "NA"), ("NA", "W")]
        )
    ]
    for length in (2, 5000):
        frame = _get_data(cls, monkeypatch, dataset, length=length)
        assert frame["company"].tolist() == ["88", "99", "Made-up Power", "NA"]
        assert frame["capacity"].dtype == "float64"
        assert frame["capacity"].isna().tolist() == [False, False, True, True]


@_CLIENTS
def test_a_unit_code_is_a_dimension_in_the_tidy_shape(
    cls: type[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that the metadata decide whether ``unit`` is a unit of measurement."""
    row = {"period": "2024", "plantid": "3", "unit": "CC1", "latitude": "31"}
    for facets, unit in ((["plantid", "unit"], None), (["plantid"], "CC1")):
        dataset = fakes._Dataset(facets, ("latitude",))
        dataset.rows = [row]
        frame = _get_data(cls, monkeypatch, dataset, tidy=True)
        assert ("unit_id" in frame) == (unit is None)
        assert frame["unit"].fillna("none").tolist() == [unit or "none"]


@pytest.mark.parametrize("method", ["to_csv", "to_excel", "to_parquet", "to_json"])
def test_writers_refuse_a_start_after_the_end(
    client: EIA, tmp_path: Path, method: str
) -> None:
    """This function checks that swapped bounds do not replace a good file by an empty one."""
    suffix = {"to_excel": "xlsx"}.get(method, method.removeprefix("to_"))
    path = tmp_path / f"price.{suffix}"
    path.write_bytes(b"what was there")
    write = getattr(client, method)
    with pytest.raises(ValueError, match="is after end="):
        write(path, route=_ROUTE, start="2020-03", end="2020-01")
    assert path.read_bytes() == b"what was there"
    write(path, route=_ROUTE, start="2020-01", end="2020-03")
    assert path.read_bytes() != b"what was there"


_CANARY = "made/up+canary=key 77"
_CANARY_QUOTED = "made%2Fup%2Bcanary%3Dkey+77"


def _failing_request(cls: type[Any], status: int, content: bytes) -> BaseException:
    """This function returns what either client raises for an answer with ``content``."""
    if cls is EIA:

        class _Session(requests.Session):
            """This class answers every request with the same page."""

            def send(  # ruff: ignore[unused-self] - overrides requests' method
                self, request: requests.PreparedRequest, **_k: Any
            ) -> requests.Response:
                """This method returns the page."""
                answer = requests.Response()
                answer.status_code = status
                answer.reason = "Made-up reason"
                answer.url = str(request.url)
                answer.request = request
                answer.headers["Content-Type"] = "text/html"
                answer._content = content
                return answer

        eia = EIA(api_key=_CANARY, session=_Session())
        with pytest.raises((ValueError, requests.RequestException)) as info:
            eia.metadata("electricity")
        return info.value

    async def _run() -> None:
        """This function makes one request."""
        page = httpx.MockTransport(
            lambda _: httpx.Response(
                status, content=content, headers={"Content-Type": "text/html"}
            )
        )
        async with httpx.AsyncClient(transport=page) as http:
            eia = client_module.AsyncEIA(api_key=_CANARY, client=http)
            await eia.metadata("electricity")

    with pytest.raises((ValueError, httpx.HTTPError)) as info_later:
        asyncio.run(_run())
    return info_later.value


@_CLIENTS
@pytest.mark.parametrize("status", [200, 403])
def test_an_error_page_is_reported_by_its_status(
    cls: type[Any], status: int, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that an HTML answer names its HTTP status and never the key."""
    page = (
        f"<html>Access denied: /v2/electricity?api_key={_CANARY_QUOTED} "
        f"(key {_CANARY}) or ?api_key={_CANARY_QUOTED[:12]}</html>"
    )
    with caplog.at_level(logging.DEBUG, logger="eia_api"):
        error: BaseException | None = _failing_request(cls, status, page.encode())
    assert str(status) in str(error)
    if status == 200:
        assert isinstance(error, ValueError)
        assert "text/html instead of JSON" in str(error)
    else:
        assert isinstance(error, (requests.HTTPError, httpx.HTTPError))
    texts = [caplog.text]
    while error is not None:
        texts += [str(error), repr(error), str(vars(error).get("doc", ""))]
        error = error.__cause__ or error.__context__
    for part in (_CANARY, _CANARY_QUOTED, "up+canary", "up%2Bcanary", "made%2Fup"):
        assert not any(part in text for text in texts), part


def test_an_answer_that_is_no_text_is_reported_by_its_status() -> None:
    """This function checks bytes that httpx cannot decode, which raise no JSON error."""
    error = _failing_request(client_module.AsyncEIA, 200, b"<\xff\xfe>")
    assert "HTTP 200" in str(error)
    assert isinstance(error, ValueError)


@_CLIENTS
def test_a_snapshot_is_replayed_without_a_key(
    cls: type[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that the saved answers need no key, and do not hold the one used."""
    monkeypatch.delenv("EIA_API_KEY", raising=False)
    monkeypatch.setenv("WRAPKIT_SNAPSHOT_DIR", str(tmp_path))
    monkeypatch.setenv("WRAPKIT_SNAPSHOT", "record")
    body = {
        "response": {"id": "electricity", "routes": []},
        # EIA repeats the query in its answer, with the key.
        "request": {
            "params": {"api_key": _CANARY},
            "url": f"/v2/electricity?api_key={_CANARY_QUOTED}",
        },
    }

    def _ask(key: str | None) -> dict[str, Any]:
        """This function asks for the metadata, answered by the made-up body if at all."""
        if cls is EIA:
            session = requests.Session()
            answer = requests.Response()
            answer.status_code = 200
            answer._content = json.dumps(body).encode()

            def _send(request: requests.PreparedRequest, **_k: Any) -> object:
                """This function returns the made-up answer."""
                answer.request, answer.url = request, str(request.url)
                return answer

            monkeypatch.setattr(session, "send", _send)
            return EIA(api_key=key, session=session).metadata("electricity")

        async def _run() -> dict[str, Any]:
            """This function makes one request."""
            page = httpx.MockTransport(lambda _: httpx.Response(200, json=body))
            async with httpx.AsyncClient(transport=page) as http:
                eia = client_module.AsyncEIA(api_key=key, client=http)
                return await eia.metadata("electricity")

        return asyncio.run(_run())

    recorded = _ask(_CANARY)
    saved = [p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file()]
    assert saved
    assert not any("canary" in text for text in saved)
    monkeypatch.setenv("WRAPKIT_SNAPSHOT", "replay")
    assert _ask(None) == recorded
    monkeypatch.delenv("WRAPKIT_SNAPSHOT")
    with pytest.raises(ValueError, match="No EIA API key configured"):
        _ask(None)
