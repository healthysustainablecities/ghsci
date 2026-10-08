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

``pedestrian_sample_model`` selects the specialised spatial support used by
the published pedestrian walkability metrics. Generic accessibility derives
mode-neutral origins from every analysis-grid cell in memory and does not read
this setting. Per-edge ``interval_m`` / ``clip_to_grid_cells`` remain
``SamplePointLoaderParams`` knobs in the typed ``sample_points`` section.
"""

from __future__ import annotations

from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    model_validator,
)

from ghsci.domain import NetworkProfile

# Spatial support used only by the specialised pedestrian/walkability metrics.
# Generic accessibility origins are derived independently from every analysis
# grid cell and never pass through the sample-point loader.
PedestrianSampleModel = Literal["network", "grid"]
NetworkBuilderBackend = Literal["legacy_osmnx_xml", "columnar_v1"]


class StreetNetworkConfig(BaseModel):
    """How the routable street network is built from OSM (Layer B intent).

    Under ``methodology: legacy_v4_16`` the network is built the way legacy GHSCI
    built it, whatever ``builder_backend`` says: with the OSMnx builder, so
    ``profile`` and ``simplify`` have to stay at their defaults
    (``ghsci_pedestrian``, true) and ``connection_threshold`` unset, or the run is
    refused."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    @model_validator(mode="before")
    @classmethod
    def _migrate_sample_model_key(cls, value: Any) -> Any:
        """Rewrite persisted pre-grid-accessibility snapshots on read.

        The old key selected generic origins. It now maps only to pedestrian
        sampling; serialization always emits the new, accurately scoped name.
        """
        if not isinstance(value, dict) or "origin_model" not in value:
            return value
        migrated = dict(value)
        old = migrated.pop("origin_model")
        migrated.setdefault(
            "pedestrian_sample_model",
            "network" if old == "street_sample_points" else old,
        )
        return migrated

    profile: NetworkProfile = "ghsci_pedestrian"
    """Travel mode the network is built for. Selects the OSM edge filter
    (which ways are traversable): ``ghsci_pedestrian`` (default) is the
    published GHSCI methodology pedestrian network — the Boeing & Higgs 2022
    tag filter. ``walking`` / ``cycling`` / ``driving`` use versioned OSMnx
    2.1 tag semantics. Every profile is built from the same raw PBF path."""

    pedestrian_sample_model: PedestrianSampleModel = "network"
    """Spatial support for pedestrian walkability metrics. ``network``
    (default) interpolates points along walkable streets following the
    published GHSCI method. ``grid`` uses one grid-cell point. This setting has
    no effect on generic grid accessibility."""

    simplify: bool = True
    """Run ``osmnx.simplify_graph`` (collapse degree-2 chain nodes into edge
    geometry, leaving intersection nodes joined by polyline edges) before
    projection. ``True`` (default) is the standard routable representation —
    routing happens between intersections, and "intersections per km" /
    edge-length metrics behave correctly. Set ``False`` only for the rare
    indicator that needs raw shape-vertex topology."""

    builder_backend: NetworkBuilderBackend = Field(
        default="columnar_v1", json_schema_extra={"x-ui": {"advanced": True}}
    )
    """Street-network construction implementation. ``columnar_v1`` is the
    certified, graph-free default. ``legacy_osmnx_xml`` remains the explicit
    rollback implementation, and the only one that builds legacy GHSCI's folded
    network: ``methodology: legacy_v4_16`` uses it whatever is set here."""

    fallback_to_legacy_on_compatibility_error: bool = Field(
        default=False, json_schema_extra={"x-ui": {"advanced": True}}
    )
    """When the columnar backend is unavailable on the current runtime, retry
    with the legacy builder. Only explicitly classified compatibility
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
    """Consolidation tolerance (metres) for intersection *counting*. A buffer of
    this radius is drawn round every junction node and touching buffers merge, so
    nodes up to twice this distance apart (24 m at the published 12 m) become one
    intersection, counted at the merged cluster's centroid, before the density /
    covariate indicators count them (published GHSCI methodology: 12 m). Never
    modifies the routing graph. ``None`` disables consolidation: every node where
    ≥ 3 street edges meet counts. Per-slug ``indicators.overrides`` still wins
    over this value."""
