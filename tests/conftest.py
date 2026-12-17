"""Shared pytest fixtures for the whole suite."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest

from eia_api import EIA
from eia_api import cli as cli_module
from tests.fakes import (
    _LOCAL_HOURLY_ROUTE,
    _LOCAL_HOURLY_ROWS,
    _MULTI,
    _MULTI_ROWS,
    _PLANT_ROUTE,
    _PLANT_ROWS,
    _fake_request,
    _tidy_request,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


# wrapkit's fixtures: a fresh throttle history, fake sleeps, a temporary home.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def fresh_throttle(wrapkit_fresh_throttles: None) -> None:
    """
    Give every test an empty shared throttle history.

    Throttles keyed by host share one request history per process, so without
    this a request in one test would make the first request of the next test
    wait.

    Args:
        wrapkit_fresh_throttles (None): wrapkit's fixture, which restores the
            real registry afterwards.
    """


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> EIA:
    """Return a client whose HTTP layer is replaced by the synthetic API."""
    eia = EIA(api_key="test-key")
    monkeypatch.setattr(eia, "_request", _fake_request)
    return eia


@pytest.fixture
def cli(client: EIA) -> cli_module._Cli:
    """The Fire CLI facade, bound to the mocked client."""
    facade = cli_module._Cli()
    facade._eia = client  # swap the real client for the offline mock
    return facade


@pytest.fixture(autouse=True)
def _reset_package_logger() -> Iterator[None]:
    """Undo any CLI logging setup a test made, so tests stay independent."""
    yield
    log = logging.getLogger("eia_api")
    for handler in list(log.handlers):
        if getattr(handler, cli_module._CLI_HANDLER_FLAG, False):
            log.removeHandler(handler)
            handler.close()
    log.setLevel(logging.NOTSET)


@pytest.fixture
def tclient(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> EIA:
    """A client whose synthetic API also serves the multi-measure routes."""
    eia = EIA(api_key="test-key")
    rows = {
        _MULTI: _MULTI_ROWS,
        _PLANT_ROUTE: _PLANT_ROWS,
        _LOCAL_HOURLY_ROUTE: _LOCAL_HOURLY_ROWS,
    }
    monkeypatch.setattr(eia, "_request", _tidy_request(rows))
    return eia
