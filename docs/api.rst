API reference
=============

Every name below is also importable from :mod:`eia_api` itself
(``from eia_api import EIA``).

Clients (``eia_api.client``)
----------------------------

.. autoclass:: eia_api.client.EIA
   :members:
   :undoc-members:
   :show-inheritance:
   :exclude-members: distribution, project_url, default_base_url,
      default_timeout, rate_limit, default_rate, throttle_key, retry_policy,
      logger, error_class, key_env, key_params, key_header, key_required,
      missing_key_message, response_encoding, default_cache_ttl,
      force_user_agent

.. autoclass:: eia_api.client.AsyncEIA
   :members:
   :undoc-members:
   :show-inheritance:
   :exclude-members: distribution, project_url, default_base_url,
      default_timeout, rate_limit, default_rate, throttle_key, retry_policy,
      logger, error_class, key_env, key_params, key_header, key_required,
      missing_key_message, response_encoding, default_cache_ttl,
      force_user_agent

Constants
---------

.. data:: eia_api.client.RATE_LIMIT

   The request limit both clients enforce, a ``wrapkit.http.RateLimit``: 2
   requests per second. EIA publishes no number, so this is the client's
   choice. ``requests_per_second`` may be lower, never higher; a higher value
   raises ``wrapkit.http.RateLimitError``.

Data objects (``eia_api.models``)
---------------------------------

.. autoclass:: eia_api.models.Route
   :no-members:

Helper modules
--------------

These modules hold the clients' pure helpers (no HTTP); their functions are
private.

.. automodule:: eia_api.query

.. automodule:: eia_api.frames

.. automodule:: eia_api.incremental

.. automodule:: eia_api.exceptions

Command line (``eia_api.cli``)
------------------------------

.. autofunction:: eia_api.cli.cli

.. autofunction:: eia_api.cli.main
