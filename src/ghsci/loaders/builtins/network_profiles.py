"""Declarative travel-mode profiles for ``NetworkLoader``.

A *profile* is the travel mode the routable street network is built for —
``walking`` / ``cycling`` / ``driving``. Each profile maps to the concrete OSM
edge-filter knobs the two reader paths need:

- **pyrosm** (offline): ``pyrosm_network_type`` selects pyrosm's
  built-in highway filter; ``edge_excludes`` optionally overrides the
  highway-exclude list (``None`` = pyrosm's built-in filter for that type).
- **overpass** (default): ``osmnx_network_type`` selects osmnx's built-in
  filter; ``overpass_filter`` optionally supplies a custom Overpass-QL filter
  (``None`` = osmnx's built-in filter for that type). This is the direct OSMnx
  graph path.

This registry is the single place that knows mode-specific edge rules — it
replaces the walking-specific constants that used to be hardcoded in
``network.py`` (the Boeing & Higgs walk regex, ``network_type="walk"``, the
pyrosm walk-exclude default). Adding a mode = adding one entry; nothing in the
loader is mode-specific anymore.

The ``walking`` entry keeps both reader configurations explicit:
``edge_excludes=None`` leaves pyrosm's built-in walking filter untouched, while
``overpass_filter`` uses the historical Boeing & Higgs regex for the direct
OSMnx path. These readers are not graph-identical; choose ``overpass`` when
OSMnx parity matters, and ``pyrosm`` when offline PBF processing matters.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

NetworkProfile = Literal["walking", "cycling", "driving"]


class NetworkProfileSpec(BaseModel):
    """Mode-specific edge rules for one travel-mode profile."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pyrosm_network_type: str
    """pyrosm ``get_network(network_type=...)`` value
    (``"walking"`` / ``"cycling"`` / ``"driving"``)."""

    osmnx_network_type: str
    """osmnx ``graph_from_polygon(network_type=...)`` value for the overpass
    reader path (``"walk"`` / ``"bike"`` / ``"drive"``)."""

    edge_excludes: list[str] | None = None
    """pyrosm highway-exclude override for this profile. ``None`` leaves
    pyrosm's built-in filter for ``pyrosm_network_type`` unchanged (the
    current default behaviour)."""

    overpass_filter: str | None = None
    """Custom Overpass-QL filter for the overpass reader path. ``None`` lets
    osmnx use its built-in filter for ``osmnx_network_type``."""


# Boeing & Higgs 2022 pedestrian filter — the historical overpass default that
# used to be hardcoded in ``NetworkLoader._read_overpass_to_graph``.
_LEGACY_WALK_OVERPASS_FILTER = (
    '["highway"]["area"!~"yes"]'
    '["highway"!~"motor|proposed|construction|abandoned|platform|raceway"]'
    '["foot"!~"no"]["service"!~"private"]["access"!~"private"]'
)


NETWORK_PROFILES: dict[str, NetworkProfileSpec] = {
    "walking": NetworkProfileSpec(
        pyrosm_network_type="walking",
        osmnx_network_type="walk",
        edge_excludes=None,  # pyrosm built-in walking filter (current default)
        overpass_filter=_LEGACY_WALK_OVERPASS_FILTER,  # current overpass default
    ),
    "cycling": NetworkProfileSpec(
        pyrosm_network_type="cycling",
        osmnx_network_type="bike",
        edge_excludes=None,
        overpass_filter=None,  # osmnx built-in bike filter
    ),
    "driving": NetworkProfileSpec(
        pyrosm_network_type="driving",
        osmnx_network_type="drive",
        edge_excludes=None,
        overpass_filter=None,  # osmnx built-in drive filter
    ),
}


def resolve_profile(profile: str) -> NetworkProfileSpec:
    """Return the :class:`NetworkProfileSpec` for ``profile`` or raise a clear
    error listing the registered profiles."""
    try:
        return NETWORK_PROFILES[profile]
    except KeyError:
        raise ValueError(
            f"NetworkLoader: unknown street-network profile {profile!r}; "
            f"registered profiles are {sorted(NETWORK_PROFILES)}."
        ) from None


__all__ = [
    "NETWORK_PROFILES",
    "NetworkProfile",
    "NetworkProfileSpec",
    "resolve_profile",
]
