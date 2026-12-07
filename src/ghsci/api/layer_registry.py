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

The ``raster`` transport is the three satellite composites (ADR 0022): the
manifest gives the address of one band's values and the frontend colours them.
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
#: What a layer is about: the layer panel's groups, in this order. ``reference`` is
#: the boundary, listed last without a heading.
LayerTheme = Literal[
    "population", "streets", "destinations", "green_space", "urban_heat", "reference"
]
#: What a raster layer's values measure; the frontend picks the ruler and the
#: number of decimals from it.
ValueUnit = Literal["ndvi", "celsius", "index"]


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
    theme: LayerTheme
    surface: bool = False
    """The layer paints the whole city, so of two that are on only one can be seen;
    the panel says which covers which. Lines, points and outlines are not surfaces."""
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
    raster_band: str | None = None
    """For a ``raster`` layer: the band of the layer's file that is drawn, by the
    name the layer's feature lists it under (``bands``)."""
    value_unit: ValueUnit | None = None
    value_scale: int = 1
    """A raster's values travel as 16-bit integers: the value times this."""


# Paint order via ``z_index``: polygons low, points/lines high so dense point
# layers stay on top and clickable.
LAYER_REGISTRY: dict[str, LayerStyle] = {
    "region": LayerStyle(
        name="Region",
        theme="reference",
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
        theme="population",
        surface=True,
        render_as="fill",
        color="#6366f1",
        z_index=20,
        transport_hint="geojson",
        default_visible=True,
        # NOTE: tiled grid_cell serves native cells from PYRAMID_NATIVE_Z (z12)
        # up and ~4-px aggregate blocks below (see FeaturePolicy in
        # ghsci/spatial/pmtiles.py). Every block carries its own average of each
        # attribute under a member cell's `id`, so this choropleth and hover
        # resolve at every zoom — no `minzoom` floor is needed and the
        # all-layers-visible rule above stands
        # (`test_all_layers_are_visible_at_every_zoom_by_default` pins it).
        # Grid cells carry the vectorised population raster as a per-cell
        # ``population_total`` observation; render them as a population choropleth.
        choropleth_attribute="population_total",
    ),
    "open_space": LayerStyle(
        name="Open spaces",
        theme="green_space",
        render_as="fill",
        color="#22c55e",
        z_index=30,
        transport_hint="geojson",
        default_visible=True,
    ),
    "pt_stop": LayerStyle(
        name="Transit stops",
        theme="destinations",
        render_as="circle",
        color="#f59e0b",
        z_index=50,
        transport_hint="geojson",
        cluster=True,
        default_visible=True,
    ),
    "poi": LayerStyle(
        name="Points of interest",
        theme="destinations",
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
        theme="streets",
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
        theme="streets",
        render_as="circle",
        color="#b07aa1",
        z_index=70,
        transport_hint="mvt",
        default_visible=True,
    ),
    # The satellite composites, one band each. Drawn under every vector layer, and
    # off when the map first opens: each paints the whole city, as Population does.
    "ndvi_year": LayerStyle(
        name="NDVI, year",
        theme="green_space",
        surface=True,
        render_as="raster",
        color="#16a34a",
        z_index=12,
        transport_hint="raster",
        scenario_aware=False,
        raster_band="ndvi",
        value_unit="ndvi",
        value_scale=10_000,
    ),
    "landsat_hot_season": LayerStyle(
        name="Surface temperature, hot season",
        theme="urban_heat",
        surface=True,
        render_as="raster",
        color="#dc2626",
        z_index=13,
        transport_hint="raster",
        scenario_aware=False,
        raster_band="lst_c",
        value_unit="celsius",
        value_scale=100,
    ),
    "s2_hot_season": LayerStyle(
        name="Built-up, hot season",
        theme="urban_heat",
        surface=True,
        render_as="raster",
        color="#78716c",
        z_index=14,
        transport_hint="raster",
        scenario_aware=False,
        raster_band="ndbi",
        value_unit="index",
        value_scale=10_000,
    ),
}


__all__ = [
    "GEOJSON_MAX_FEATURES",
    "MAX_TILE_ZOOM",
    "LAYER_REGISTRY",
    "LayerStyle",
    "LayerTheme",
    "RenderAs",
    "TransportHint",
    "ValueUnit",
]
