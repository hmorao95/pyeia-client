"""Typed records of :mod:`eia_api`: :class:`Route`, one node of the API route tree."""

from __future__ import annotations

from dataclasses import dataclass  # Builds the immutable Route value type.


@dataclass(frozen=True)
class Route:
    """
    Immutable metadata describing a single node in the EIA API route tree.

    Browsing the API yields a list of child routes, each carrying a short path
    ``id`` (the segment appended to the parent route), a human-readable ``name``
    and a longer ``description``. This small value type pairs those together so
    callers can present or navigate the tree without re-parsing raw JSON. It is
    declared with ``@dataclass(frozen=True)`` to make instances hashable and safe
    to reuse.

    Attributes:
        id (str): Path segment identifying the route, e.g. ``"retail-sales"``.
        name (str): Human-readable route name.
        description (str): Longer prose description of the route's contents.
    """

    id: str
    name: str
    description: str

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        """
        Return a compact ``"id — name"`` representation of the route.

        Returns:
            str: The route id followed by its name.
        """
        return f"{self.id} — {self.name}"
