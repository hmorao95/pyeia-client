"""Tests for :mod:`eia_api.exceptions`."""

from __future__ import annotations

from wrapkit import http

from eia_api import exceptions


def test_rate_limit_error_is_wrapkits() -> None:
    """RateLimitError is re-exported from wrapkit."""
    assert exceptions.RateLimitError is http.RateLimitError
