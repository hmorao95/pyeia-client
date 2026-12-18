"""
This module defines the exceptions raised by :mod:`eia_api`.

The package defines no exception class of its own: a bad argument raises
``ValueError``, an error answer ``RuntimeError``, and transport failures
raise ``requests`` or ``httpx`` errors with the key masked.
:class:`~wrapkit.http.RateLimitError` (from wrapkit, re-exported here) is
raised for a request rate above :data:`~eia_api.client.RATE_LIMIT`.
"""

from __future__ import annotations  # For postponed evaluation of annotations

# Raised by wrapkit's throttle for a rate above the limit.
from wrapkit.http import RateLimitError  # For re-exporting wrapkit's rate-limit error

__all__ = ["RateLimitError"]
