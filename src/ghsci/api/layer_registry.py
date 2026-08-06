"""Presentation + transport metadata for Explore map layers, keyed by
``type_slug``.

This is UI/presentation metadata, deliberately NOT in the canonical data model
(``feature_type`` carries the structural ``geometry_family``) and NOT in the
resolver (which bootstraps the canonical ``feature_type`` rows). It is the single
source of truth the layers manifest joins with live feature counts to tell the
frontend how to fetch + draw each layer.

Transport is resolved per layer at manifest time:
- ``transport_hint`` is the static default,
- a ``geojson``-hinted layer whose current feature count exceeds
  ``GEOJSON_MAX_FEATURES`` is promoted to ``mvt`` (logged),
- ``mvt`` / ``raster`` hints are always honored.

Slice 1 registers the GeoJSON spine (region, grid_cell); later slices extend
this with the point/network (MVT) and population (raster) layers.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

TransportHint = Literal["geojson", "mvt", "raster"]
RenderAs = Literal["fill", "line", "circle", "raster"]

# A ``geojson``-hinted layer whose current feature count exceeds this is
# promoted to ``mvt`` by the manifest. One tunable knob — see
# ``layers_service.resolve_transport`` (which logs every promotion).
GEOJSON_MAX_FEATURES = 15_000

# The deepest zoom the DYNAMIC tile route will generate — the route's own path
# bound and what the manifest advertises for a layer served that way. A
# PMTiles-served layer advertises its ARCHIVE's maximum instead, which is
# lower; a client that assumes this value for an archive asks for tiles the
# archive does not contain and the layer vanishes above the archive's top zoom.
MAX_TILE_ZOOM = 22


LayerRole = Literal["result", "input", "reference"]


class LayerStyle(BaseModel):
    """Static presentation + transport metadata for one ``type_slug``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    role: LayerRole = "input"
    """What the layer IS to the user, so one panel can group by role instead of
    splitting inputs and outputs across separate pages: ``input`` = ingested data
    the analysis consumes, ``reference`` = context (the region boundary),
    ``result`` = an indicator surface. Ordering stays ``z_index``; this is grouping
    only. Indicator surfaces are joined client-side onto grid_cell/sample_point
    geometry and never enter this registry, so nothing is ``result`` here yet — the
    value is declared because the frontend panel groups over the same vocabulary."""
    render_as: RenderAs
    color: str
    z_index: int
    transport_hint: TransportHint
    minzoom: int = 0
    cluster: bool = False
    default_visible: bool = False
    scenario_aware: bool = True
    choropleth_attribute: str | None = None
    """When set, the layer is drawn as a graduated choropleth coloured by this
    observation ``attribute_key`` (a per-feature ``curated.observation`` value),
    instead of a flat fill. The geojson serve path joins this attribute onto each
    feature's ``properties`` so the frontend can build a data-driven ramp + a
    matching legend. ``None`` ⇒ flat single-colour fill (the default)."""


# Paint order via ``z_index``: polygons low, points/lines high so dense point
# layers stay on top and clickable.
LAYER_REGISTRY: dict[str, LayerStyle] = {
    "region": LayerStyle(
        name="Region",
        role="reference",
        render_as="line",
        color="#0ea5e9",
        z_index=10,
        transport_hint="geojson",
        default_visible=True,
    ),
    # Every available layer is visible at the initial camera zoom. Visibility is
    # predictable and independent of zoom; users may still toggle layers in the
    # Explore panel.
    "grid_cell": LayerStyle(
        name="Population",
        render_as="fill",
        color="#6366f1",
        z_index=20,
        transport_hint="geojson",
        default_visible=True,
        # NOTE: tiled grid_cell is COMPLETE only from z8 up. Tippecanoe's
        # tiny-polygon reduction merges cells once they quantize under a tile unit:
        # measured whole (33,072) at z8 and above, then 18,182 at z7 and a single
        # merged polygon at z0. A `minzoom=8` floor would make the layer absent
        # rather than partial below that, but it would contradict the rule above —
        # and `test_all_layers_are_visible_at_every_zoom_by_default` pins that rule
        # deliberately — so the reduction is documented, not silently overridden.
        # A 100 m cell is under a tenth of a pixel at z7, so this is only reachable
        # by zooming far outside the study area.
        # Grid cells carry the vectorised population raster as a per-cell
        # ``population_total`` observation; render them as a population choropleth.
        choropleth_attribute="population_total",
    ),
    "open_space": LayerStyle(
        name="Open spaces",
        render_as="fill",
        color="#22c55e",
        z_index=30,
        transport_hint="geojson",
        default_visible=True,
    ),
    "pt_stop": LayerStyle(
        name="Transit stops",
        render_as="circle",
        color="#f59e0b",
        z_index=50,
        transport_hint="geojson",
        cluster=True,
        default_visible=True,
    ),
    "poi": LayerStyle(
        name="Points of interest",
        render_as="circle",
        color="#e15759",
        z_index=60,
        transport_hint="geojson",
        cluster=True,
        default_visible=True,
    ),
    # Heavy layer (~20k LINESTRING edges at Las Palmas) → MVT. Edges live in the
    # network sentinel's on-disk GeoParquet (not curated.feature); served via the
    # DuckDB MVT path's network branch. baseline-only (a single on-disk artifact).
    "network": LayerStyle(
        name="Street network",
        render_as="line",
        color="#737373",
        z_index=40,
        transport_hint="mvt",
        default_visible=True,
        scenario_aware=False,
    ),
    # Heavy layer (~41k points at Las Palmas) → MVT. No GeoJSON clustering with
    # vector tiles; rendered as raw circles.
    "sample_point": LayerStyle(
        name="Sample points",
        render_as="circle",
        color="#b07aa1",
        z_index=70,
        transport_hint="mvt",
        default_visible=True,
    ),
}


__all__ = [
    "GEOJSON_MAX_FEATURES",
    "MAX_TILE_ZOOM",
    "LAYER_REGISTRY",
    "LayerStyle",
    "RenderAs",
    "TransportHint",
]
