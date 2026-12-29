"""Presentation + transport metadata for Explore map layers, keyed by
layer id.

One ``feature_type`` can back several layers (the grid's attributes, a composite's
bands), so each entry names its own: data URLs and counts go by feature type,
identity (raster key, name, UI state) by layer id.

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

The ``raster`` transport is the grid's attributes (Population and the heat index's
inputs) and the bands of the three satellite composites (ADR 0022): the manifest gives
the TileJSON of one value raster and the frontend colours it (ADR 0027).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from ghsci.loaders.builtins._heat_keys import INPUT_COLUMNS
from ghsci.storage.interfaces.feature import BlockRule, block_rule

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

GRID = "grid_cell"
#: The grid layer of the people in each cell.
POPULATION = "population_total"


class LayerStyle(BaseModel):
    """Static presentation + transport metadata for one layer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    feature_type: str
    """The ``type_slug`` of the features the layer draws; several may share one."""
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
    """The grid layer (ADR 0028) this layer is coloured by, drawn as a value raster;
    an export gives it as a property of each feature. ``None`` ⇒ flat single-colour
    fill (the default)."""
    raster_band: str | None = None
    """For a ``raster`` layer: the band of the layer's file that is drawn, by the
    name the layer's feature lists it under (``bands``)."""
    value_unit: ValueUnit | None = None
    unit_label: str | None = None
    """What the values are, as the legend shows it; ``value_unit`` only formats the
    numbers."""


# Paint order via ``z_index``: polygons low, points/lines high so dense point
# layers stay on top and clickable.
LAYER_REGISTRY: dict[str, LayerStyle] = {
    "region": LayerStyle(
        name="Region",
        feature_type="region",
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
    "population": LayerStyle(
        name="Population",
        feature_type=GRID,
        theme="population",
        surface=True,
        render_as="fill",
        color="#6366f1",
        z_index=20,
        # Served as the value raster of ``population_total`` (ADR 0027).
        transport_hint="raster",
        default_visible=True,
        # The people of each grid cell are the grid layer ``population_total``; render
        # the cells as a population choropleth.
        choropleth_attribute=POPULATION,
        unit_label="people",
    ),
    "open_space": LayerStyle(
        name="Open spaces",
        feature_type="open_space",
        theme="green_space",
        render_as="fill",
        color="#22c55e",
        z_index=30,
        transport_hint="geojson",
        default_visible=True,
    ),
    "pt_stop": LayerStyle(
        name="Transit stops",
        feature_type="pt_stop",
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
        feature_type="poi",
        theme="destinations",
        render_as="circle",
        color="#e15759",
        z_index=60,
        transport_hint="geojson",
        # Not clustered: a cluster carries no category_id, and a layer filter does
        # not take hidden points out of a cluster's count.
        cluster=False,
        default_visible=True,
    ),
    # Heavy layer (~20k LINESTRING edges at Las Palmas) → MVT. Edges live in the
    # network sentinel's on-disk GeoParquet (not curated.feature); served via the
    # DuckDB MVT path's network branch. baseline-only (a single on-disk artifact).
    "network": LayerStyle(
        name="Street network",
        feature_type="network",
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
        feature_type="sample_point",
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
        feature_type="ndvi_year",
        theme="green_space",
        surface=True,
        render_as="raster",
        color="#16a34a",
        z_index=12,
        transport_hint="raster",
        scenario_aware=False,
        raster_band="ndvi",
        value_unit="ndvi",
    ),
    # The ten inputs of the heat vulnerability index: three are composite bands at their
    # own resolution, seven are grid layers. The temperature is one of those, so that its
    # map ends at the study area as its city figure does. All cover the whole city and are off at first,
    # under every other layer; the panel lists them in this order.
    "heat_lst": LayerStyle(
        name="Land surface temperature",
        feature_type=GRID,
        theme="urban_heat",
        surface=True,
        render_as="fill",
        color="#dc2626",
        z_index=0,
        transport_hint="raster",
        scenario_aware=False,
        choropleth_attribute=INPUT_COLUMNS["lst"][0],
        value_unit="celsius",
        unit_label="°C",
    ),
    "heat_albedo": LayerStyle(
        name="Surface reflectivity",
        feature_type="landsat_hot_season",
        theme="urban_heat",
        surface=True,
        render_as="raster",
        color="#eab308",
        z_index=1,
        transport_hint="raster",
        scenario_aware=False,
        raster_band="albedo",
        value_unit="index",
        unit_label="albedo (0 to 1)",
    ),
    "heat_ndvi": LayerStyle(
        name="Hot-season vegetation",
        feature_type="s2_hot_season",
        theme="urban_heat",
        surface=True,
        render_as="raster",
        color="#65a30d",
        z_index=2,
        transport_hint="raster",
        scenario_aware=False,
        raster_band="ndvi",
        value_unit="ndvi",
        unit_label="NDVI (-1 to 1)",
    ),
    "heat_ndbi": LayerStyle(
        name="Built-up surface",
        feature_type="s2_hot_season",
        theme="urban_heat",
        surface=True,
        render_as="raster",
        color="#78716c",
        z_index=3,
        transport_hint="raster",
        scenario_aware=False,
        raster_band="ndbi",
        value_unit="index",
        unit_label="NDBI (-1 to 1)",
    ),
    "heat_lcz_rank": LayerStyle(
        name="Heat-keeping urban form",
        feature_type=GRID,
        theme="urban_heat",
        surface=True,
        render_as="fill",
        color="#c2410c",
        z_index=4,
        transport_hint="raster",
        scenario_aware=False,
        choropleth_attribute=INPUT_COLUMNS["lcz"][0],
        unit_label="rank (1 to 17)",
    ),
    "heat_pop_density": LayerStyle(
        name="Population density around each square",
        feature_type=GRID,
        theme="urban_heat",
        surface=True,
        render_as="fill",
        color="#4f46e5",
        z_index=5,
        transport_hint="raster",
        scenario_aware=False,
        choropleth_attribute=INPUT_COLUMNS["popd"][0],
        unit_label="people per km²",
    ),
    "heat_vulnerable_pct": LayerStyle(
        name="Young children and older people",
        feature_type=GRID,
        theme="urban_heat",
        surface=True,
        render_as="fill",
        color="#db2777",
        z_index=6,
        transport_hint="raster",
        scenario_aware=False,
        choropleth_attribute=INPUT_COLUMNS["popv"][0],
        unit_label="% of people",
    ),
    "heat_child_dependency": LayerStyle(
        name="Child dependency",
        feature_type=GRID,
        theme="urban_heat",
        surface=True,
        render_as="fill",
        color="#0891b2",
        z_index=7,
        transport_hint="raster",
        scenario_aware=False,
        choropleth_attribute=INPUT_COLUMNS["cdr"][0],
        unit_label="children per 100",
    ),
    "heat_hdi_deprivation": LayerStyle(
        name="Low human development",
        feature_type=GRID,
        theme="urban_heat",
        surface=True,
        render_as="fill",
        color="#7c3aed",
        z_index=8,
        transport_hint="raster",
        scenario_aware=False,
        choropleth_attribute=INPUT_COLUMNS["shdi"][0],
        unit_label="deprivation (0 to 100)",
    ),
    "heat_infant_mortality": LayerStyle(
        name="High infant mortality",
        feature_type=GRID,
        theme="urban_heat",
        surface=True,
        render_as="fill",
        color="#9f1239",
        z_index=9,
        transport_hint="raster",
        scenario_aware=False,
        choropleth_attribute=INPUT_COLUMNS["imr"][0],
        unit_label="deprivation (0 to 100)",
    ),
}


def grid_attribute_layers() -> list[tuple[str, LayerStyle]]:
    """``(layer id, style)`` of every layer that shows an attribute of the grid."""
    return [
        (layer_id, style)
        for layer_id, style in LAYER_REGISTRY.items()
        if style.feature_type == GRID and style.choropleth_attribute is not None
    ]


def layer_rule(style: LayerStyle) -> BlockRule:
    """The overview rule (``block_rule``) of a grid-attribute layer: Population is a
    count, the heat inputs are per-cell levels."""
    return block_rule(
        "count" if style.choropleth_attribute == POPULATION else None, None
    )


#: Attributes a feature type's vector tiles carry besides ``id`` and ``name``: what the
#: map paints or filters on. The POIs are coloured and filtered by category.
TILE_ATTRIBUTES: dict[str, tuple[str, ...]] = {"poi": ("category_id",)}

__all__ = [
    "GRID",
    "POPULATION",
    "TILE_ATTRIBUTES",
    "GEOJSON_MAX_FEATURES",
    "MAX_TILE_ZOOM",
    "LAYER_REGISTRY",
    "LayerStyle",
    "LayerTheme",
    "RenderAs",
    "TransportHint",
    "ValueUnit",
    "grid_attribute_layers",
    "layer_rule",
]
