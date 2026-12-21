"""The map's layers by id: which feature type each draws, and how its values read."""

from __future__ import annotations

import pytest

from ghsci.loaders.builtins._heat_keys import INPUT_COLUMNS
from ghsci.spatial.layer_registry import (
    LAYER_REGISTRY,
    grid_attribute_layers,
    layer_rule,
)

pytestmark = pytest.mark.unit

_HEAT = {
    "heat_lst": ("landsat_hot_season", "°C"),
    "heat_albedo": ("landsat_hot_season", "albedo (0 to 1)"),
    "heat_ndvi": ("s2_hot_season", "NDVI (-1 to 1)"),
    "heat_ndbi": ("s2_hot_season", "NDBI (-1 to 1)"),
    "heat_lcz_rank": ("grid_cell", "rank (1 to 17)"),
    "heat_pop_density": ("grid_cell", "people per km²"),
    "heat_vulnerable_pct": ("grid_cell", "% of people"),
    "heat_child_dependency": ("grid_cell", "children per 100"),
    "heat_hdi_deprivation": ("grid_cell", "deprivation (0 to 100)"),
    "heat_infant_mortality": ("grid_cell", "deprivation (0 to 100)"),
}


def test_layer_ids_and_feature_types() -> None:
    own = (
        "region",
        "open_space",
        "pt_stop",
        "poi",
        "network",
        "sample_point",
        "ndvi_year",
    )
    assert {i: s.feature_type for i, s in LAYER_REGISTRY.items()} == (
        {"population": "grid_cell"}
        | {i: feature_type for i, (feature_type, _) in _HEAT.items()}
        | {slug: slug for slug in own}
    )


def test_every_heat_input_shown_by_exactly_one_layer() -> None:
    shown = [s.choropleth_attribute for s in LAYER_REGISTRY.values()] + [
        s.raster_band
        for s in LAYER_REGISTRY.values()
        if s.feature_type.endswith("hot_season")
    ]
    # satellite input -> the composite band that shows it
    bands = {"lst": "lst", "lsa": "albedo", "ndvi": "ndvi", "ndbi": "ndbi"}
    for k, (key, _) in INPUT_COLUMNS.items():
        if k == "land":
            continue
        assert shown.count(bands.get(k, key)) == 1, k


def test_unit_labels() -> None:
    assert {i: LAYER_REGISTRY[i].unit_label for i in _HEAT} == {
        i: unit for i, (_, unit) in _HEAT.items()
    }


def test_heat_layers_wait_to_be_chosen_under_every_other_layer() -> None:
    heat = [LAYER_REGISTRY[i] for i in _HEAT]
    for style in heat:
        assert (style.theme, style.surface) == ("urban_heat", True)
        assert not style.default_visible and not style.scenario_aware
    order = [s.z_index for s in heat]
    assert len(set(order)) == len(order)
    assert max(order) < min(
        s.z_index for i, s in LAYER_REGISTRY.items() if i not in _HEAT
    )


def test_layer_rule() -> None:
    """Population is a count, so an overview block takes its busiest cell; every
    other grid layer is averaged."""
    rules = {i: layer_rule(style) for i, style in grid_attribute_layers()}
    grid = [i for i, (feature_type, _) in _HEAT.items() if feature_type == "grid_cell"]
    assert rules == {"population": "peak"} | dict.fromkeys(grid, "mean")
