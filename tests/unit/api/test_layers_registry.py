"""Tier 2 — layer registry validity + transport resolution."""

from __future__ import annotations

import pytest

from ghsci.api.layer_registry import (
    GEOJSON_MAX_FEATURES,
    LAYER_REGISTRY,
    LayerStyle,
)
from ghsci.api.layers_service import resolve_transport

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
}


@pytest.mark.unit
def test_registry_slugs_are_known() -> None:
    assert set(LAYER_REGISTRY).issubset(_KNOWN_SLUGS)


@pytest.mark.unit
def test_slice1_spine_layers_present() -> None:
    for slug in ("region", "grid_cell"):
        assert slug in LAYER_REGISTRY
        assert LAYER_REGISTRY[slug].transport_hint == "geojson"


@pytest.mark.unit
def test_grid_cell_is_presented_as_population_layer() -> None:
    style = LAYER_REGISTRY["grid_cell"]
    assert style.name == "Population"
    assert style.choropleth_attribute == "population_total"


@pytest.mark.unit
def test_all_layers_are_visible_at_every_zoom_by_default() -> None:
    defaults = [slug for slug, style in LAYER_REGISTRY.items() if style.default_visible]
    assert defaults == list(LAYER_REGISTRY)
    assert {style.minzoom for style in LAYER_REGISTRY.values()} == {0}


@pytest.mark.unit
def test_heavy_layers_use_mvt_hint() -> None:
    # sample_point (~41k at Las Palmas) is served as vector tiles.
    assert LAYER_REGISTRY["sample_point"].transport_hint == "mvt"
    assert LAYER_REGISTRY["sample_point"].cluster is False


@pytest.mark.unit
def test_resolve_transport_geojson_below_threshold() -> None:
    style = LAYER_REGISTRY["grid_cell"]
    assert resolve_transport(style, GEOJSON_MAX_FEATURES) == "geojson"


@pytest.mark.unit
def test_resolve_transport_promotes_geojson_to_mvt_over_threshold() -> None:
    style = LAYER_REGISTRY["grid_cell"]
    assert resolve_transport(style, GEOJSON_MAX_FEATURES + 1) == "mvt"


@pytest.mark.unit
def test_resolve_transport_mvt_hint_never_demoted() -> None:
    mvt_style = LayerStyle(
        name="Sample points",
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
