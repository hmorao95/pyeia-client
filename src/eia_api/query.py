"""This module builds EIA API v2 requests: route paths, ``/data`` parameters and the sort order (no HTTP)."""

from __future__ import annotations  # For postponed evaluation of annotations

from collections.abc import Iterable, Mapping  # For checking facet filter shapes
from typing import TYPE_CHECKING, Any  # For type hints

if TYPE_CHECKING:
    # Imported only for type checking to keep the runtime import graph small;
    # these names are used purely in annotations.
    from collections.abc import Sequence  # For argument types


def _norm_route(route: str) -> str:
    """
    This function canonicalises a user-supplied route path (shared by both clients).

    Trims surrounding slashes/whitespace and drops a trailing ``/data`` segment,
    so ``"/electricity/retail-sales/data/"`` and ``"electricity/retail-sales"``
    address the same node. The ``/data`` and ``/facet`` suffixes are appended by
    the client, never by the caller.

    Args:
        route (str): The route path as supplied by the caller.

    Returns:
        str: The cleaned route with no leading/trailing slash and no trailing
        ``/data`` segment.
    """
    cleaned = route.strip().strip("/")
    if cleaned.endswith("/data"):
        cleaned = cleaned[: -len("/data")].strip("/")
    return cleaned


def _encode_data_params(
    *,
    columns: list[str],
    facets: Mapping[str, str | Iterable[str]] | None,
    frequency: str | None,
    start: str | None,
    end: str | None,
    sort: Sequence[tuple[str, str]],
    offset: int,
    length: int,
) -> list[tuple[str, str]]:
    """
    This function encodes a data query into the API's bracketed query parameters.

    The EIA API expects repeated bracketed keys (``data[]``, ``facets[<id>][]``,
    ``sort[<i>][column]``), represented here as a list of (name, value) pairs so
    the HTTP client sends each occurrence. See :meth:`EIA.get_data` for meanings.

    Args:
        columns (list[str]): Value-column ids for ``data[]``.
        facets (Mapping[str, str | Iterable[str]] | None): Facet filters.
        frequency (str | None): Requested periodicity.
        start (str | None): Inclusive lower period bound.
        end (str | None): Inclusive upper period bound.
        sort (Sequence[tuple[str, str]]): Sort keys.
        offset (int): Row offset.
        length (int): Page size.

    Returns:
        list[tuple[str, str]]: The encoded query parameters (without the key).

    Raises:
        ValueError: If ``facets`` is not a mapping (for example the raw text of
            a CLI ``--facets`` value that could not be parsed), or if a facet is
            given an empty list of values.
    """
    if facets is not None and not isinstance(facets, Mapping):
        msg = (
            "facets must be a mapping of facet id to value(s), such as "
            f"{{stateid: [CO, TX]}}; got {type(facets).__name__} {facets!r}."
        )
        raise ValueError(msg)
    params: list[tuple[str, str]] = []
    if frequency:
        params.append(("frequency", frequency))
    params.extend(("data[]", col) for col in columns)
    for facet_id, values in (facets or {}).items():
        # Accept a single value (a plain string, or a number such as a plant
        # id that the CLI parsed as an int), not only an iterable.
        if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
            items: list[object] = [values]
        else:
            items = list(values)
        if not items:
            # An empty list would drop the filter and fetch every value.
            msg = (
                f"facets[{facet_id!r}] is an empty list; pass at least one value, "
                "or leave the facet out to fetch all of its values."
            )
            raise ValueError(msg)
        params.extend((f"facets[{facet_id}][]", str(v)) for v in items)
    if start:
        params.append(("start", str(start)))
    if end:
        params.append(("end", str(end)))
    for i, (column, direction) in enumerate(sort):
        params.extend(
            [(f"sort[{i}][column]", column), (f"sort[{i}][direction]", direction)]
        )
    params.extend([("offset", str(offset)), ("length", str(length))])
    return params


def _total_sort(
    sort: Sequence[tuple[str, str]] | None, meta: Mapping[str, Any]
) -> list[tuple[str, str]]:
    """
    This function extends the sort keys so they put every row of a dataset in one fixed order.

    The API pages with ``offset``/``length``, so rows that tie on every sort key
    may come back in a different order from one page to the next and be
    repeated or skipped at a page boundary. A row is identified by its period
    and its facet values, so ``period`` and then each facet id from the route's
    metadata are appended (ascending) after the caller's keys, unless already
    there. With no ``sort`` the keys start from ``period`` ascending.

    Args:
        sort (Sequence[tuple[str, str]] | None): The caller's
            ``(column, direction)`` keys, or ``None`` for the default.
        meta (Mapping[str, Any]): The dataset's metadata (its ``facets`` list).

    Returns:
        list[tuple[str, str]]: The caller's keys followed by the tie-breakers.
    """
    keys = list(sort or [("period", "asc")])
    facet_ids = [
        str(f["id"])
        for f in meta.get("facets", []) or []
        if isinstance(f, dict) and f.get("id")
    ]
    named = {column for column, _ in keys}
    for column in ["period", *facet_ids]:
        if column not in named:
            keys.append((column, "asc"))
            named.add(column)
    return keys
