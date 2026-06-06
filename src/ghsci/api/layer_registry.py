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


class LayerStyle(BaseModel):
    """Static presentation + transport metadata for one ``type_slug``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    render_as: RenderAs
    color: str
    z_index: int
    transport_hint: TransportHint
    minzoom: int = 0
    cluster: bool = False
    default_visible: bool = False
    scenario_aware: bool = True


# Paint order via ``z_index``: polygons low, points/lines high so dense point
# layers stay on top and clickable.
LAYER_REGISTRY: dict[str, LayerStyle] = {
    "region": LayerStyle(
        name="Region",
        render_as="line",
        color="#0ea5e9",
        z_index=10,
        transport_hint="geojson",
        default_visible=True,
    ),
    "grid_cell": LayerStyle(
        name="Grid cells",
        render_as="fill",
        color="#6366f1",
        z_index=20,
        transport_hint="geojson",
        default_visible=True,
    ),
    "open_space": LayerStyle(
        name="Open spaces",
        render_as="fill",
        color="#22c55e",
        z_index=30,
        transport_hint="geojson",
    ),
    "pt_stop": LayerStyle(
        name="Transit stops",
        render_as="circle",
        color="#f59e0b",
        z_index=50,
        transport_hint="geojson",
        cluster=True,
    ),
    "poi": LayerStyle(
        name="Points of interest",
        render_as="circle",
        color="#ec4899",
        z_index=60,
        transport_hint="geojson",
        cluster=True,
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
        scenario_aware=False,
    ),
    # Heavy layer (~41k points at Las Palmas) → MVT. No GeoJSON clustering with
    # vector tiles; rendered as raw circles.
    "sample_point": LayerStyle(
        name="Sample points",
        render_as="circle",
        color="#a855f7",
        z_index=70,
        transport_hint="mvt",
    ),
}


__all__ = [
    "GEOJSON_MAX_FEATURES",
    "LAYER_REGISTRY",
    "LayerStyle",
    "RenderAs",
    "TransportHint",
]
