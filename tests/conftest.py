"""This module provides shared pytest fixtures for the whole suite."""

from __future__ import annotations  # For postponed evaluation of annotations

import logging  # For resetting the package logger
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pytest  # For fixtures and monkeypatching

from eia_api import EIA  # For the client the fixtures build
from eia_api import cli as cli_module  # For the CLI facade
from tests.fakes import (
    _LOCAL_HOURLY_ROUTE,  # For the local-hourly route
    _LOCAL_HOURLY_ROWS,  # For the local-hourly rows
    _MULTI,  # For the multi-measure route
    _MULTI_ROWS,  # For the multi-measure rows
    _PLANT_ROUTE,  # For the power-plant route
    _PLANT_ROWS,  # For the power-plant rows
    _fake_request,  # For the synthetic API
    _tidy_request,  # For extending the synthetic API with data routes
)

if TYPE_CHECKING:
    from collections.abc import Iterator  # For the fixture's return type
    from pathlib import Path  # For the temporary path type


# wrapkit's fixtures: a fresh throttle history, fake sleeps, a temporary home.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def fresh_throttle(wrapkit_fresh_throttles: None) -> None:
    """
    This function gives every test an empty shared throttle history.

    Throttles keyed by host share one request history per process, so without
    this a request in one test would make the first request of the next test
    wait.

    Args:
        wrapkit_fresh_throttles (None): wrapkit's fixture, which restores the
            real registry afterwards.
    """


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> EIA:
    """This function returns a client whose HTTP layer is replaced by the synthetic API."""
    eia = EIA(api_key="test-key")
    monkeypatch.setattr(eia, "_request", _fake_request)
    return eia


@pytest.fixture
def cli(client: EIA) -> cli_module._Cli:
    """This function returns the Fire CLI facade, bound to the mocked client."""
    facade = cli_module._Cli()
    facade._eia = client  # swap the real client for the offline mock
    return facade


@pytest.fixture(autouse=True)
def _reset_package_logger() -> Iterator[None]:
    """This function undoes any CLI logging setup a test made, so tests stay independent."""
    yield
    log = logging.getLogger("eia_api")
    for handler in list(log.handlers):
        if getattr(handler, cli_module._CLI_HANDLER_FLAG, False):
            log.removeHandler(handler)
            handler.close()
    log.setLevel(logging.NOTSET)


@pytest.fixture
def tclient(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> EIA:
    """This function returns a client whose synthetic API also serves the multi-measure routes."""
    eia = EIA(api_key="test-key")
    rows = {
        _MULTI: _MULTI_ROWS,
        _PLANT_ROUTE: _PLANT_ROWS,
        _LOCAL_HOURLY_ROUTE: _LOCAL_HOURLY_ROWS,
    }
    monkeypatch.setattr(eia, "_request", _tidy_request(rows))
    return eia
