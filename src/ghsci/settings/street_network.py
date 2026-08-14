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

from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    model_validator,
)

from ghsci.domain import NetworkProfile

# Where accessibility origins come from. ``street_sample_points`` = the GHSCI
# method (Liu et al. 2022): points interpolated along the network. ``grid`` =
# the industry-standard method (r5py / Conveyal / IPEA): one origin per
# population grid-cell centroid. Both produce ``sample_point`` features feeding
# the same indicator graph.
OriginModel = Literal["street_sample_points", "grid"]
NetworkBuilderBackend = Literal["legacy_osmnx_xml", "columnar_v1"]


class StreetNetworkConfig(BaseModel):
    """How the routable street network is built from OSM (Layer B intent)."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    profile: NetworkProfile = "ghsci_pedestrian"
    """Travel mode the network is built for. Selects the OSM edge filter
    (which ways are traversable): ``ghsci_pedestrian`` (default) is the
    published GHSCI methodology pedestrian network — the Boeing & Higgs 2022
    tag filter. ``walking`` / ``cycling`` / ``driving`` use versioned OSMnx
    2.1 tag semantics. Every profile is built from the same raw PBF path."""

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

    builder_backend: NetworkBuilderBackend = Field(
        default="legacy_osmnx_xml", json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Street-network construction implementation. ``legacy_osmnx_xml`` is
    the deployment-safe default. ``columnar_v1`` is the opt-in, graph-free
    single-pass builder and must complete the representative-city rollout gate
    before becoming the default."""

    fallback_to_legacy_on_compatibility_error: bool = Field(
        default=False, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """When the opt-in columnar backend is unavailable on the current runtime,
    retry with the legacy builder. Only explicitly classified compatibility
    failures qualify; data corruption, empty topology, projection, parity, and
    resource failures always fail closed. Disabled by default so operator intent
    and benchmark results remain visible."""

    @model_validator(mode="after")
    def _fallback_requires_columnar(self) -> Self:
        if (
            self.fallback_to_legacy_on_compatibility_error
            and self.builder_backend != "columnar_v1"
        ):
            raise ValueError(
                "fallback_to_legacy_on_compatibility_error requires "
                "builder_backend='columnar_v1'"
            )
        return self

    retain_all: bool = False
    """``False`` (default) keeps only the largest weakly-connected component
    (legacy v0). ``True`` keeps every island."""

    connection_threshold: PositiveInt | None = None
    """Drop weakly-connected components below this node count. ``None``
    (default) keeps whatever the largest-component / ``retain_all`` logic
    produced."""

    intersection_count_tolerance_m: PositiveFloat | None = Field(
        default=12.0, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Consolidation tolerance (metres) for intersection *counting* — merge
    street-intersection nodes within this distance into one intersection
    before the density / covariate indicators count them (published GHSCI
    methodology: 12 m). Never modifies the routing graph. ``None`` disables
    consolidation: every node where ≥ 3 street edges meet counts. Per-slug
    ``indicators.overrides`` still wins over this value."""
