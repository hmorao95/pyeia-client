"""
This module is the public package interface for :mod:`eia_api`.

This package wraps the U.S. Energy Information Administration (EIA) API v2. The
implementation lives in :mod:`eia_api.client` (the clients),
:mod:`eia_api.models` (:class:`~eia_api.models.Route`), :mod:`eia_api.query`,
:mod:`eia_api.frames`, :mod:`eia_api.incremental`, :mod:`eia_api.exceptions`
and :mod:`eia_api.cli` (the command line); the names most callers need are
re-exported here so that a simple ``from eia_api import EIA`` is enough to get
started.

Exports:
    EIA: The main (synchronous) client for browsing routes and downloading data.
    AsyncEIA: The asynchronous client (``httpx``-backed); also reachable as
        ``EIA.AsyncAPI``.
    RATE_LIMIT: The request limit the clients enforce (2 requests per second;
        EIA publishes no number).
    Route: Immutable metadata (id, name, description) for one node of the API
        route tree.
    main: Entry point for the ``python-fire`` command-line interface.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from eia_api.cli import main  # For re-exporting the CLI entry point
from eia_api.client import EIA, RATE_LIMIT, AsyncEIA  # For the public clients and limit
from eia_api.models import Route  # For re-exporting the route record

#: The package version (also in pyproject.toml and CITATION.cff).
__version__ = "0.9.0"

__all__ = ["EIA", "RATE_LIMIT", "AsyncEIA", "Route", "main"]
