"""``StreetNetworkConfig`` — typed, first-class street-network settings.

Layer-B (user intent) configuration for how the routable street network is
built from OSM. Replaces the former untyped ``ProjectSources.network_overrides``
dict: these are real settings *in* the process, not "overrides" of anything.

The headline knob is ``profile`` — the travel mode the network is built for
(walking / cycling / driving). The mode drives the OSM edge filter; the concrete
mode-specific rules live in the loader's declarative profile registry
(``ghsci.loaders.builtins.network_profiles``), so adding a mode is a one-line
registry entry, not a config or loader change.

Resolver-owned plumbing (``feature_type_id``, ``region_record_ref``) and the
metric ``target_crs`` (derived from the project's ``metric_crs``) are *not* here
— the user configures intent, the resolver wires identity.

Sampling (``interval_m`` / ``clip_to_grid_cells``) and the ``origin_model``
selector are intentionally *not* in this model yet — they belong to the
accessibility/origin work and arrive in the travel-mode-dimension slice.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, PositiveFloat, PositiveInt

# Must match the keys of ``ghsci.loaders.builtins.network_profiles.NETWORK_PROFILES``
# (enforced by tests). Defined here independently so the settings layer does not
# import the loaders layer.
NetworkProfile = Literal["walking", "cycling", "driving"]


class StreetNetworkConfig(BaseModel):
    """How the routable street network is built from OSM (Layer B intent)."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    profile: NetworkProfile = "walking"
    """Travel mode the network is built for. Selects the OSM edge filter
    (which ways are traversable): ``walking`` (default; v1 indicators are
    pedestrian) / ``cycling`` / ``driving``."""

    simplify: bool = False
    """Run ``osmnx.simplify_graph`` (collapse degree-2 chain nodes into edge
    geometry) before consolidation/projection. Legacy v0 used ``True``."""

    intersection_tolerance_m: PositiveFloat | None = 10.0
    """Merge nodes within this many metres via
    ``osmnx.consolidate_intersections`` (legacy default 10 m; typical urban
    range 5–20 m). ``None`` skips consolidation entirely."""

    retain_all: bool = False
    """``False`` (default) keeps only the largest weakly-connected component
    (legacy v0). ``True`` keeps every island."""

    connection_threshold: PositiveInt | None = None
    """Drop weakly-connected components below this node count. ``None``
    (default) keeps whatever the largest-component / ``retain_all`` logic
    produced."""

    reader: Literal["pyrosm", "overpass"] = "pyrosm"
    """Network reader. ``pyrosm`` (default) reads OsmLoader's offline PBF —
    reproducible, airgap-friendly. ``overpass`` queries the Overpass API via
    osmnx (legacy GHSCI v0 reproducibility mode; needs internet)."""

    overpass_date: str | None = None
    """ISO-8601 timestamp/date to pin the Overpass snapshot. Only meaningful
    when ``reader="overpass"``."""

    edge_filter_overrides: list[str] | None = None
    """Advanced: override the profile's pyrosm highway-exclude list. ``None``
    uses the profile default. (Legacy-parity example: the walk filter that
    keeps ``cycleway``.)"""

    overpass_filter_override: str | None = None
    """Advanced: override the profile's Overpass-QL filter (overpass reader
    only). ``None`` uses the profile default."""
