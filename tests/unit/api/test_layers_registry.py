"""Tier 2 — layer registry validity + transport resolution."""

from __future__ import annotations

import pytest

from ghsci.api.layers_service import resolve_transport
from ghsci.spatial.layer_registry import (
    GEOJSON_MAX_FEATURES,
    LAYER_REGISTRY,
    LayerStyle,
)

# Canonical feature-type slugs bootstrapped by the resolver (+ raster). Every
# registry entry must name one of these — no bogus layers.
_KNOWN_SLUGS = {
    "region",
    "grid_cell",
    "sample_point",
    "network",
    "poi",
    "open_space",
    "pt_stop",
    "population",
    # the satellite composites, each a feature type of its own (ADR 0022)
    "ndvi_year",
    "landsat_hot_season",
    "s2_hot_season",
}
_BANDS = {"ndvi_year", "heat_lst", "heat_albedo", "heat_ndvi", "heat_ndbi"}
_HEAT = {i for i, style in LAYER_REGISTRY.items() if style.theme == "urban_heat"}


@pytest.mark.unit
def test_registry_feature_types_are_known() -> None:
    feature_types = {style.feature_type for style in LAYER_REGISTRY.values()}
    assert feature_types <= _KNOWN_SLUGS


@pytest.mark.unit
def test_slice1_spine_layers_present() -> None:
    assert LAYER_REGISTRY["region"].transport_hint == "geojson"
    # Population is a value raster (ADR 0027)
    assert LAYER_REGISTRY["population"].transport_hint == "raster"


@pytest.mark.unit
def test_grid_cell_is_presented_as_population_layer() -> None:
    style = LAYER_REGISTRY["population"]
    assert style.name == "Population"
    assert style.choropleth_attribute == "population_total"


@pytest.mark.unit
def test_all_layers_are_visible_at_every_zoom_by_default() -> None:
    """All but the satellite bands and the heat inputs: each paints the whole city, as
    Population does, so they wait to be chosen (the owner's call, 2026-12-07)."""
    defaults = {slug for slug, style in LAYER_REGISTRY.items() if style.default_visible}
    assert defaults == set(LAYER_REGISTRY) - _BANDS - _HEAT
    assert {style.minzoom for style in LAYER_REGISTRY.values()} == {0}


@pytest.mark.unit
def test_the_satellite_layers_are_rasters_of_one_named_band() -> None:
    from ghsci.imagery import heat_ee, legacy_grid
    from ghsci.loaders.builtins import ndvi_year

    bands = {
        "ndvi_year": ndvi_year.BANDS,
        # legacy's cells.tif, the file the route reads
        "landsat_hot_season": legacy_grid.band_names(heat_ee.BANDS["landsat"]),
        "s2_hot_season": legacy_grid.band_names(heat_ee.BANDS["sentinel2"]),
    }
    for layer_id in _BANDS:
        style = LAYER_REGISTRY[layer_id]
        assert (style.transport_hint, style.render_as) == ("raster", "raster")
        assert style.surface and not style.scenario_aware
        # a band the loader writes, or the route has nothing to draw
        assert style.raster_band in bands[style.feature_type]
        assert style.value_unit is not None
    rasters = {s for s, style in LAYER_REGISTRY.items() if style.raster_band}
    assert rasters == _BANDS


@pytest.mark.unit
def test_surfaces_are_the_layers_that_paint_the_whole_city() -> None:
    surfaces = {slug for slug, style in LAYER_REGISTRY.items() if style.surface}
    assert surfaces == {"population"} | _BANDS | _HEAT
    # under every line and point, so those stay readable on top
    others = [s.z_index for s in LAYER_REGISTRY.values() if not s.surface]
    assert max(LAYER_REGISTRY[s].z_index for s in surfaces) < min(
        z for z in others if z > LAYER_REGISTRY["region"].z_index
    )


@pytest.mark.unit
def test_heavy_layers_use_mvt_hint() -> None:
    # sample_point (~41k at Las Palmas) is served as vector tiles.
    assert LAYER_REGISTRY["sample_point"].transport_hint == "mvt"
    assert LAYER_REGISTRY["sample_point"].cluster is False


@pytest.mark.unit
def test_resolve_transport_geojson_below_threshold() -> None:
    style = LAYER_REGISTRY["region"]
    assert resolve_transport(style, GEOJSON_MAX_FEATURES) == "geojson"


@pytest.mark.unit
def test_resolve_transport_promotes_geojson_to_mvt_over_threshold() -> None:
    style = LAYER_REGISTRY["region"]
    assert resolve_transport(style, GEOJSON_MAX_FEATURES + 1) == "mvt"
    # a raster is never promoted
    population = LAYER_REGISTRY["population"]
    assert resolve_transport(population, GEOJSON_MAX_FEATURES + 1) == "raster"


@pytest.mark.unit
def test_resolve_transport_mvt_hint_never_demoted() -> None:
    mvt_style = LayerStyle(
        name="Sample points",
        feature_type="sample_point",
        theme="streets",
        render_as="circle",
        color="#b07aa1",
        z_index=70,
        transport_hint="mvt",
    )
    assert resolve_transport(mvt_style, 1) == "mvt"
    assert resolve_transport(mvt_style, GEOJSON_MAX_FEATURES + 1) == "mvt"
