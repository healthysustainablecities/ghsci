"""Tier 2 — the metric-family projection over the indicator registry.

Verifies that grain rollups group into one family via their aggregate edges, that
the edge-less population-density concept groups via its explicit ``metric_family``
tag, and that the projection partitions the catalog (every slug in exactly one
family).

Grouping only. ``MetricFamily`` is structural — reader-facing copy and the portal
narrowing are ``published_metrics()``, covered by ``test_published_metrics.py``.
The partition asserted here is what makes that narrowing principled: the published
set is a subset of a known-complete cover, not an arbitrary list."""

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
        # The walking distance the grid score cuts, tagged into the family.
        ("grid_cell", "grid_distance_fresh_food_market_m"),
        ("grid_cell", "pct_access_500m_fresh_food_market_score"),
        ("region", "pop_pct_access_500m_fresh_food_market_score"),
    ]


def test_population_density_groups_two_direct_grains_via_explicit_tag() -> None:
    """No aggregate edge links the grid + region pop-density indicators (region is
    Σpop/Σarea, not a mean of cells), so they group only via the metric_family tag."""
    fam = _by_key()["population_density"]
    assert [(m.grain, m.slug) for m in fam.grains] == [
        ("grid_cell", "population_per_sqkm"),
        ("region", "pop_per_sqkm"),
    ]


def test_sample_point_count_groups_grid_and_region_via_explicit_tag() -> None:
    """``grid_sample_point_count`` (grid) + ``urban_sample_point_count`` (region) are one
    concept at two grains with no aggregate edge, so they group via the metric_family
    tag — same shape as population density."""
    fam = _by_key()["sample_point_count"]
    assert [(m.grain, m.slug) for m in fam.grains] == [
        ("grid_cell", "grid_sample_point_count"),
        ("region", "urban_sample_point_count"),
    ]


def test_distance_producer_is_a_sample_point_singleton() -> None:
    fam = _by_key()["sp_distance_fresh_food_market_m"]
    assert [(m.grain, m.slug) for m in fam.grains] == [
        ("sample_point", "sp_distance_fresh_food_market_m")
    ]


def test_tagged_base_and_untagged_rollups_are_one_family() -> None:
    """A rollup inherits its ROOT's tag, not the root's slug.

    ``sp_local_nh_avg_pop_density`` carries a ``metric_family`` tag; its grid and
    region rollups carry none. Falling back to the root *slug* filed the base under
    its tag and the rollups under ``sp_local_nh_avg_pop_density`` — one concept
    split across two families, the coarser one keyed by a slug that was not a member
    of it, and each rendered as a near-duplicate row in the portal."""
    families = _by_key()
    fam = families["neighbourhood_population_density"]
    assert [(m.grain, m.slug) for m in fam.grains] == [
        ("sample_point", "sp_local_nh_avg_pop_density"),
        ("grid_cell", "local_nh_population_density"),
        ("region", "pop_nh_pop_density"),
    ]
    # The producer's slug must not survive as a family key of its own.
    assert "sp_local_nh_avg_pop_density" not in families
    assert "sp_local_nh_avg_intersection_density" not in families


def test_the_population_grid_columns_join_their_region_figures() -> None:
    """Legacy keeps area, population, intersection count and intersection density on
    each grid cell as well as on the city (S3.6). The grid slug joins the region
    slug's family by the explicit tag, so the picker shows one metric with a map grid
    and a whole-city figure and no new editorial copy is needed. Area is the
    exception: a cell's area is the grid's own geometry, not the map reading of the
    study area's, so it is a family of its own and City area has no map."""
    families = _by_key()
    assert [(m.grain, m.slug) for m in families["region_area_sqkm"].grains] == [
        ("region", "region_area_sqkm")
    ]
    assert [(m.grain, m.slug) for m in families["grid_area_sqkm"].grains] == [
        ("grid_cell", "grid_area_sqkm")
    ]
    for key, grid_slug in {
        "region_population": "grid_population",
        "intersection_count": "grid_intersection_count",
        "intersections_per_sqkm": "grid_intersections_per_sqkm",
    }.items():
        assert [(m.grain, m.slug) for m in families[key].grains] == [
            ("grid_cell", grid_slug),
            ("region", key),
        ]


def test_families_partition_the_catalog() -> None:
    """Every registered slug appears in exactly one family — no loss, no overlap."""
    families = metric_families()
    family_slugs = [m.slug for f in families for m in f.grains]
    all_slugs = {s.slug for s in indicator_registry.all_specs()}
    assert len(family_slugs) == len(set(family_slugs)), "a slug appears twice"
    assert set(family_slugs) == all_slugs, "families don't cover the catalog exactly"
