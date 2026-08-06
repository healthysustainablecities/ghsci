"""Tier 2 — the metric-family projection over the indicator registry.

Verifies that grain rollups group into one family via their aggregate edges, that
the edge-less population-density concept groups via its explicit ``metric_family``
tag, and that the projection partitions the catalog (every slug in exactly one
family)."""

from __future__ import annotations

from ghsci.indicators import builtins  # noqa: F401  (side-effect: registers builtins)
from ghsci.indicators.metrics import MetricFamily, metric_families
from ghsci.indicators.registry import indicator_registry


def _by_key() -> dict[str, MetricFamily]:
    return {f.key: f for f in metric_families()}


def test_access_family_spans_three_grains_finest_to_coarsest() -> None:
    fam = _by_key()["sp_access_fresh_food_market_score"]
    assert [(m.grain, m.slug) for m in fam.grains] == [
        ("sample_point", "sp_access_fresh_food_market_score"),
        ("grid_cell", "pct_access_500m_fresh_food_market_score"),
        ("region", "pop_pct_access_500m_fresh_food_market_score"),
    ]
    # The choropleth grain is the default display grain when present.
    assert fam.default_grain == "grid_cell"


def test_population_density_groups_two_direct_grains_via_explicit_tag() -> None:
    """No aggregate edge links the grid + region pop-density indicators (region is
    Σpop/Σarea, not a mean of cells), so they group only via the metric_family tag."""
    fam = _by_key()["population_density"]
    assert [(m.grain, m.slug) for m in fam.grains] == [
        ("grid_cell", "population_per_sqkm"),
        ("region", "pop_per_sqkm"),
    ]
    assert fam.default_grain == "grid_cell"


def test_sample_point_count_groups_grid_and_region_via_explicit_tag() -> None:
    """``grid_sample_point_count`` (grid) + ``urban_sample_point_count`` (region) are one
    concept at two grains with no aggregate edge, so they group via the metric_family
    tag — same shape as population density."""
    fam = _by_key()["sample_point_count"]
    assert [(m.grain, m.slug) for m in fam.grains] == [
        ("grid_cell", "grid_sample_point_count"),
        ("region", "urban_sample_point_count"),
    ]
    assert fam.default_grain == "grid_cell"


def test_distance_producer_is_a_sample_point_singleton() -> None:
    fam = _by_key()["sp_distance_fresh_food_market_m"]
    assert [(m.grain, m.slug) for m in fam.grains] == [
        ("sample_point", "sp_distance_fresh_food_market_m")
    ]
    assert fam.default_grain == "sample_point"


def test_region_only_covariate_defaults_to_region() -> None:
    fam = _by_key()["intersection_count"]
    assert [m.grain for m in fam.grains] == ["region"]
    assert fam.default_grain == "region"


def test_families_partition_the_catalog() -> None:
    """Every registered slug appears in exactly one family — no loss, no overlap."""
    families = metric_families()
    family_slugs = [m.slug for f in families for m in f.grains]
    all_slugs = {s.slug for s in indicator_registry.all_specs()}
    assert len(family_slugs) == len(set(family_slugs)), "a slug appears twice"
    assert set(family_slugs) == all_slugs, "families don't cover the catalog exactly"
