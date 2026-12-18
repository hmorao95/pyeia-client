"""This module tests :mod:`eia_api.exceptions`."""

from __future__ import annotations  # For postponed evaluation of annotations

from wrapkit import http  # For wrapkit's rate-limit error

from eia_api import exceptions  # For the package's re-exported error


def test_rate_limit_error_is_wrapkits() -> None:
    """This function checks that RateLimitError is re-exported from wrapkit."""
    assert exceptions.RateLimitError is http.RateLimitError
