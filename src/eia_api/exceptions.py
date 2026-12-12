"""
Exceptions raised by :mod:`eia_api`.

The package defines no exception class of its own: a bad argument raises
``ValueError``, an error answer ``RuntimeError``, and transport failures
raise ``requests`` or ``httpx`` errors with the key masked.
:class:`~wrapkit.http.RateLimitError` (from wrapkit, re-exported here) is
raised for a request rate above :data:`~eia_api.client.RATE_LIMIT`.
"""

from __future__ import annotations

# Raised by wrapkit's throttle for a rate above the limit.
from wrapkit.http import RateLimitError

__all__ = ["RateLimitError"]
