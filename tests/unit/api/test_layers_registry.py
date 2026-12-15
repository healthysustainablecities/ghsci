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
_RASTERS = {"ndvi_year", "landsat_hot_season", "s2_hot_season"}


@pytest.mark.unit
def test_registry_slugs_are_known() -> None:
    assert set(LAYER_REGISTRY).issubset(_KNOWN_SLUGS)


@pytest.mark.unit
def test_slice1_spine_layers_present() -> None:
    assert LAYER_REGISTRY["region"].transport_hint == "geojson"
    # Population is a value raster (ADR 0027)
    assert LAYER_REGISTRY["grid_cell"].transport_hint == "raster"


@pytest.mark.unit
def test_grid_cell_is_presented_as_population_layer() -> None:
    style = LAYER_REGISTRY["grid_cell"]
    assert style.name == "Population"
    assert style.choropleth_attribute == "population_total"


@pytest.mark.unit
def test_all_layers_are_visible_at_every_zoom_by_default() -> None:
    """All but the satellite composites: each paints the whole city, as Population
    does, so they wait to be chosen (the owner's call, 2026-12-07)."""
    defaults = {slug for slug, style in LAYER_REGISTRY.items() if style.default_visible}
    assert defaults == set(LAYER_REGISTRY) - _RASTERS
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
    for slug in _RASTERS:
        style = LAYER_REGISTRY[slug]
        assert (style.transport_hint, style.render_as) == ("raster", "raster")
        assert style.surface and not style.scenario_aware
        # a band the loader writes, or the route has nothing to draw
        assert style.raster_band in bands[slug]
        assert style.value_unit is not None and style.value_scale > 1
    rasters = {s for s, style in LAYER_REGISTRY.items() if style.raster_band}
    assert rasters == _RASTERS


@pytest.mark.unit
def test_surfaces_are_the_layers_that_paint_the_whole_city() -> None:
    surfaces = {slug for slug, style in LAYER_REGISTRY.items() if style.surface}
    assert surfaces == {"grid_cell"} | _RASTERS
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
    population = LAYER_REGISTRY["grid_cell"]
    assert resolve_transport(population, GEOJSON_MAX_FEATURES + 1) == "raster"


@pytest.mark.unit
def test_resolve_transport_mvt_hint_never_demoted() -> None:
    mvt_style = LayerStyle(
        name="Sample points",
        theme="streets",
        render_as="circle",
        color="#b07aa1",
        z_index=70,
        transport_hint="mvt",
    )
    assert resolve_transport(mvt_style, 1) == "mvt"
    assert resolve_transport(mvt_style, GEOJSON_MAX_FEATURES + 1) == "mvt"


def test_baked_result_sets_reads_the_asset_metadata_dict() -> None:
    """``pmtiles_layers`` stores ``asset.metadata_json`` itself, so the baked
    slugs and the bake key's result sets sit directly on the dict passed in.

    The regression this guards: the read was ``getattr(archive, "metadata_json")``,
    which on a plain dict returns ``None`` unconditionally. Every layer therefore
    serialized an empty baked list, the client never took the baked paint path,
    and the tiles carried 15 unused attributes while the map kept setting 365k
    feature-state keys. Every other tier — export, archive metadata, OpenAPI schema,
    component wiring — was correct, which is precisely why nothing else caught it.
    """
    from ghsci.api.layers_service import _baked_result_sets

    metadata = {
        "baked_indicators": ["a", "b"],
        "bake_inputs": {"result_sets": {"a": ["rs-a"], "b": ["rs-b1", "rs-b2"]}},
    }
    assert _baked_result_sets(metadata) == {"a": ["rs-a"], "b": ["rs-b1", "rs-b2"]}
    assert _baked_result_sets(None) == {}
    assert _baked_result_sets({}) == {}
    # An archive with no bake key says nothing about which sets it carries.
    assert _baked_result_sets({"baked_indicators": ["a"]}) == {}
    # Only slugs the archive lists as baked, and only well-formed id lists.
    assert _baked_result_sets(
        {
            "baked_indicators": ["a", 3, "c"],
            "bake_inputs": {
                "result_sets": {"a": ["rs-a"], "c": ["rs-c", 4], "d": ["x"]}
            },
        }
    ) == {"a": ["rs-a"]}
