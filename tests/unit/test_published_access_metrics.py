"""The "Access to X" card: the map shows walking distance, the city shows the share."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ghsci.indicators import builtins  # noqa: F401  (registers builtins)
from ghsci.indicators._metric_labels import BASIS_NOTES
from ghsci.indicators.builtins.destinations import (
    ROUTED,
    access_share_slug,
    grid_access_slug,
    grid_distance_slug,
)
from ghsci.indicators.metrics import published_metrics

KEYS = [d.key for d in ROUTED if d.published] + ["pt_any"]


def _grains(key: str, **kw: object) -> dict[str, object]:
    metric = next(
        m
        for m in published_metrics(**kw)
        if grid_distance_slug(key) in {g.slug for g in m.grains}
    )
    return {g.grain: g for g in metric.grains}


@pytest.mark.unit
@pytest.mark.parametrize("key", KEYS)
def test_map_is_distance_and_city_is_share(key: str) -> None:
    grains = _grains(key)
    assert grains["grid_cell"].slug == grid_distance_slug(key)
    assert grains["grid_cell"].unit_label == "metres to the nearest"
    assert grains["region"].slug == access_share_slug(key)
    assert grains["region"].unit_label == "% with access"
    assert grid_access_slug(key) not in {
        g.slug for m in published_metrics() for g in m.grains
    }


@pytest.mark.unit
def test_mixed_support_is_stated_on_the_city_figure() -> None:
    grains = _grains(
        "bar", methodology=SimpleNamespace(grid_access_from_sample_points=True)
    )
    assert grains["region"].basis_note == BASIS_NOTES["mixed_support"]
    assert grains["grid_cell"].basis_note != BASIS_NOTES["mixed_support"]
    assert _grains("bar")["region"].basis_note != BASIS_NOTES["mixed_support"]


@pytest.mark.unit
def test_duplicate_cards_are_hidden_but_still_computed() -> None:
    from ghsci.indicators.registry import indicator_registry

    hidden = {
        "mean_walkability",
        "mean_daily_living",
        "mean_nh_pop_density",
        "mean_nh_intersection_density",
        grid_distance_slug("pt_osm_any"),
        grid_distance_slug("pt_gtfs_any"),
        access_share_slug("pt_osm_any"),
        access_share_slug("pt_gtfs_any"),
    }
    shown = {g.slug for m in published_metrics() for g in m.grains}
    assert not hidden & shown
    registered = {s.slug for s in indicator_registry.all_specs()}
    assert hidden <= registered
    assert {
        grid_distance_slug("pt_any"),
        grid_distance_slug("pt_gtfs_freq_20"),
        grid_distance_slug("pt_gtfs_freq_30"),
    } <= shown
