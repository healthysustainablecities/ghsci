"""Declarative travel-mode profiles for ``NetworkLoader``.

A *profile* is the travel mode the routable street network is built for —
``ghsci_pedestrian`` / ``walking`` / ``cycling`` / ``driving``. Each profile
maps to the concrete OSM edge-filter knobs the two reader paths need:

- **pyrosm** (offline): ``pyrosm_network_type`` selects pyrosm's
  built-in highway filter; ``edge_excludes`` optionally overrides the
  highway-exclude list (``None`` = pyrosm's built-in filter for that type).
- **overpass** (default): ``osmnx_network_type`` selects osmnx's built-in
  filter; ``overpass_filter`` optionally supplies a custom Overpass-QL filter
  (``None`` = osmnx's built-in filter for that type). This is the direct OSMnx
  graph path.

This registry is the single place that knows mode-specific edge rules — it
replaces the walking-specific constants that used to be hardcoded in
``network.py``. Adding a mode = adding one entry; nothing in the loader is
mode-specific anymore.

``ghsci_pedestrian`` (the default) is the published GHSCI methodology network:
the Boeing & Higgs 2022 custom Overpass filter under the ``overpass`` reader
(byte-identical to legacy v0's ``network_analysis.pedestrian`` query, so a
date-pinned build replicates the published network exactly), and the
legacy-parity highway-exclude list under ``pyrosm``. ``walking`` / ``cycling``
/ ``driving`` are the pure OSMnx/pyrosm built-in filters. The two readers are
not graph-identical; choose ``overpass`` when published/OSMnx parity matters,
and ``pyrosm`` when offline PBF processing matters.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

NetworkProfile = Literal["ghsci_pedestrian", "walking", "cycling", "driving"]


class NetworkProfileSpec(BaseModel):
    """Mode-specific edge rules for one travel-mode profile."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pyrosm_network_type: str
    """pyrosm ``get_network(network_type=...)`` value
    (``"walking"`` / ``"cycling"`` / ``"driving"`` — ``ghsci_pedestrian``
    builds on pyrosm's ``"walking"`` type)."""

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


# Boeing & Higgs 2022 pedestrian filter — byte-identical to legacy v0's
# ``network_analysis.pedestrian`` Overpass query (config.yml), the published
# GHSCI street-network definition.
_GHSCI_PEDESTRIAN_OVERPASS_FILTER = (
    '["highway"]["area"!~"yes"]'
    '["highway"!~"motor|proposed|construction|abandoned|platform|raceway"]'
    '["foot"!~"no"]["service"!~"private"]["access"!~"private"]'
)

# Legacy-parity pyrosm highway-exclude list (keeps ``cycleway``) — the closest
# pyrosm equivalent of the Overpass filter above; the overpass reader remains
# the parity-exact path.
_GHSCI_PEDESTRIAN_EDGE_EXCLUDES = [
    "motor",
    "proposed",
    "construction",
    "abandoned",
    "platform",
    "raceway",
    "motorway",
    "motorway_link",
]


NETWORK_PROFILES: dict[str, NetworkProfileSpec] = {
    "ghsci_pedestrian": NetworkProfileSpec(
        pyrosm_network_type="walking",
        osmnx_network_type="walk",
        edge_excludes=_GHSCI_PEDESTRIAN_EDGE_EXCLUDES,
        overpass_filter=_GHSCI_PEDESTRIAN_OVERPASS_FILTER,
    ),
    "walking": NetworkProfileSpec(
        pyrosm_network_type="walking",
        osmnx_network_type="walk",
        edge_excludes=None,  # pyrosm built-in walking filter
        overpass_filter=None,  # osmnx built-in walk filter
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
