"""``StreetNetworkConfig`` — typed, first-class street-network settings.

Layer-B (user intent) configuration for how the routable street network is
built from OSM. Replaces the former untyped ``ProjectSources.network_overrides``
dict: these are real settings *in* the process, not "overrides" of anything.

The headline knob is ``profile`` — the travel mode the network is built for
(ghsci_pedestrian / walking / cycling / driving). The mode drives the OSM edge
filter; the concrete mode-specific rules live in the loader's declarative
profile registry (``ghsci.loaders.builtins.network_profiles``), so adding a
mode is a one-line registry entry, not a config or loader change.

Resolver-owned plumbing (``feature_type_id``, ``region_record_ref``) and the
metric ``target_crs`` (derived from the project's ``metric_crs``) are *not* here
— the user configures intent, the resolver wires identity.

``origin_model`` selects where accessibility origins come from: the GHSCI
street-sample-point method (points interpolated along the network) or the
industry-standard grid method (one origin per population grid-cell centroid).
Both feed the *same* indicator graph at ``sample_point`` grain — the selector
only changes how origin points are generated, never the indicator definitions
(indicators stay input-agnostic). Per-edge ``interval_m`` /
``clip_to_grid_cells`` remain ``SamplePointLoaderParams`` knobs (the fast-follow
typed ``sample_points`` section), not Layer-B intent.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt

# Must match the keys of ``ghsci.loaders.builtins.network_profiles.NETWORK_PROFILES``
# (enforced by tests). Defined here independently so the settings layer does not
# import the loaders layer.
NetworkProfile = Literal["ghsci_pedestrian", "walking", "cycling", "driving"]

# Where accessibility origins come from. ``street_sample_points`` = the GHSCI
# method (Liu et al. 2022): points interpolated along the network. ``grid`` =
# the industry-standard method (r5py / Conveyal / IPEA): one origin per
# population grid-cell centroid. Both produce ``sample_point`` features feeding
# the same indicator graph.
OriginModel = Literal["street_sample_points", "grid"]


class StreetNetworkConfig(BaseModel):
    """How the routable street network is built from OSM (Layer B intent)."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    profile: NetworkProfile = "ghsci_pedestrian"
    """Travel mode the network is built for. Selects the OSM edge filter
    (which ways are traversable): ``ghsci_pedestrian`` (default) is the
    published GHSCI methodology pedestrian network — the Boeing & Higgs 2022
    custom Overpass filter, byte-identical to legacy v0 under the ``overpass``
    reader. ``walking`` / ``cycling`` / ``driving`` use the OSMnx (overpass
    reader) or pyrosm built-in filters for that mode."""

    origin_model: OriginModel = "street_sample_points"
    """Where accessibility origins come from. ``street_sample_points``
    (default) is the GHSCI method — points interpolated every ``interval_m``
    along the network (Liu et al. 2022). ``grid`` is the industry-standard
    method — one origin per population grid-cell centroid (r5py / Conveyal /
    IPEA). Both emit ``sample_point`` features into the *same* indicator graph,
    so the choice never changes an indicator's definition; with ``grid`` each
    cell carries exactly one origin (its centroid), so per-cell aggregation is
    an identity rather than a mean over many points."""

    simplify: bool = True
    """Run ``osmnx.simplify_graph`` (collapse degree-2 chain nodes into edge
    geometry, leaving intersection nodes joined by polyline edges) before
    projection. ``True`` (default) is the standard routable representation —
    routing happens between intersections, and "intersections per km" /
    edge-length metrics behave correctly. Set ``False`` only for the rare
    indicator that needs raw shape-vertex topology."""

    retain_all: bool = False
    """``False`` (default) keeps only the largest weakly-connected component
    (legacy v0). ``True`` keeps every island."""

    connection_threshold: PositiveInt | None = None
    """Drop weakly-connected components below this node count. ``None``
    (default) keeps whatever the largest-component / ``retain_all`` logic
    produced."""

    reader: Literal["overpass", "pyrosm"] = "overpass"
    """Network reader. ``overpass`` (default) queries the Overpass API via
    osmnx, matching the direct OSMnx network path. ``pyrosm`` reads
    OsmLoader's offline PBF — reproducible and airgap-friendly, but not
    graph-identical to OSMnx/Overpass."""

    overpass_date: str | None = None
    """ISO-8601 timestamp/date to pin the Overpass snapshot — the strict
    reproducibility option: the same date always rebuilds the same network.
    Setting it disables the ``overpass_max_age_days`` freshness window. Only
    meaningful when ``reader="overpass"``."""

    overpass_max_age_days: PositiveInt | None = Field(
        default=30, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Freshness window (days) for the Overpass-built network. Re-applies
    within a window reuse the cached graph; when the window rolls, the next
    apply re-queries *current* Overpass data. ``None`` = never auto-refresh
    (the first build is reused until "Refresh sources" or a config change).
    Ignored when an explicit ``overpass_date`` is set (strict pin wins) or
    when ``reader="pyrosm"`` (the PBF bytes are fingerprinted instead)."""

    edge_filter_overrides: list[str] | None = None
    """Advanced: override the profile's pyrosm highway-exclude list. ``None``
    uses the profile default (``ghsci_pedestrian`` ships the legacy-parity
    list that keeps ``cycleway``)."""

    overpass_filter_override: str | None = None
    """Advanced: override the profile's Overpass-QL filter (overpass reader
    only). ``None`` uses the profile default."""

    intersection_count_tolerance_m: PositiveFloat | None = Field(
        default=12.0, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Consolidation tolerance (metres) for intersection *counting* — merge
    street-intersection nodes within this distance into one intersection
    before the density / covariate indicators count them (published GHSCI
    methodology: 12 m). Never modifies the routing graph. ``None`` disables
    consolidation: every node where ≥ 3 street edges meet counts. Per-slug
    ``indicators.overrides`` still wins over this value."""
