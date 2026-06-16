"""Tier 1 / 2 — verify M10.4d decorators (Family 4 + 5) register
correctly with the right grouping primitives wired up.

The full end-to-end exercising of grouped_by + closure walks lives
in ``test_indicator_worker_m10_4a.py``; here we just check the
decorator metadata and the per-indicator kernel shape.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest

from ghsci.indicators import indicator_registry


@pytest.fixture(autouse=True)
def _restore_indicator_registry() -> Iterator[None]:
    snapshot = dict(indicator_registry._kernels)  # noqa: SLF001
    try:
        yield
    finally:
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(snapshot)  # noqa: SLF001


@dataclass
class _Row:
    feature_id: Any
    value_numeric: float | None
    attribute_key: str = ""


def _fid(label: str) -> UUID:
    return UUID(int=hash(label) & ((1 << 128) - 1))


def _all_specs() -> list[Any]:
    indicator_registry._kernels.clear()  # noqa: SLF001
    import ghsci.indicators.builtins.access_scores as access_scores
    import ghsci.indicators.builtins.accessibility as accessibility
    import ghsci.indicators.builtins.city_aggregations as city_aggs
    import ghsci.indicators.builtins.composites as composites
    import ghsci.indicators.builtins.density as density
    import ghsci.indicators.builtins.grid_aggregations as grid_aggs
    import ghsci.indicators.builtins.population_per_sqkm as population

    for module in (
        accessibility,
        access_scores,
        density,
        composites,
        grid_aggs,
        city_aggs,
        population,
    ):
        importlib.reload(module)
    return indicator_registry.all_specs()


# ---- registration coverage -----------------------------------------


def test_family_4_registers_five_grid_aggregations() -> None:
    _all_specs()
    expected = {
        "pct_access_500m_fresh_food_market_score",
        "pct_access_500m_convenience_score",
        "pct_access_500m_pt_any_score",
        "pct_access_500m_public_open_space_any_score",
        "local_walkability",
    }
    actual = {s.slug for s in indicator_registry.all_specs()}
    assert expected.issubset(actual)


def test_family_5_registers_five_city_aggregations() -> None:
    _all_specs()
    expected = {
        "pop_pct_access_500m_fresh_food_market_score",
        "pop_pct_access_500m_pt_any_score",
        "pop_nh_pop_density",
        "pop_nh_intersection_density",
        "pop_walkability",
    }
    actual = {s.slug for s in indicator_registry.all_specs()}
    assert expected.issubset(actual)


def test_total_v1_indicator_count_after_4d() -> None:
    """48 = 34 (post-Phase-1 unified set) + 14 grid/city promotions added in the
    indicator-unification Phase 2: 6 Family-4 grid aggregations
    (pct_access_* for pt_osm_any / public_open_space_large / pt_gtfs_any /
    pt_gtfs_freq_30 / pt_gtfs_freq_20, plus local_daily_living) + 8 Family-5
    city aggregations (pop_pct_access_* for convenience / pt_osm_any /
    public_open_space_any / public_open_space_large / pt_gtfs_any /
    pt_gtfs_freq_30 / pt_gtfs_freq_20, plus pop_daily_living). The 4 region
    covariates land in Phase 3 → final 52."""
    assert len(_all_specs()) == 48


# ---- Phase 2 grid/city promotions ----------------------------------


def test_phase2_grid_promotions_register_as_percent() -> None:
    """The 5 new Family-4 ``pct_access_*`` grid promotions are percent-scaled
    [0, 100] grid-cell aggregations of their sample-point upstream."""
    _all_specs()
    pairs = {
        "pct_access_500m_pt_osm_any_score": "sp_access_pt_osm_any_score",
        "pct_access_500m_public_open_space_large_score": (
            "sp_access_public_open_space_large_score"
        ),
        "pct_access_500m_pt_gtfs_any_score": "sp_access_pt_gtfs_any_score",
        "pct_access_500m_pt_gtfs_freq_30_score": "sp_access_pt_gtfs_freq_30_score",
        "pct_access_500m_pt_gtfs_freq_20_score": "sp_access_pt_gtfs_freq_20_score",
    }
    for slug, upstream in pairs.items():
        spec = indicator_registry.get_spec(slug)
        assert spec.result_grain == "grid_cell"
        assert spec.unit == "percent_0_100"
        assert spec.valid_max == 100.0
        sp = spec.inputs["sp_scores"]
        assert sp.dependency_indicator_slug == upstream
        assert sp.grouped_by == "grid_cell"


def test_phase2_city_promotions_register_as_percent() -> None:
    """The 7 new Family-5 ``pop_pct_access_*`` city promotions are
    population-weighted means of the already-percent Family-4 grid values, so
    they inherit [0, 100] (no re-scaling)."""
    _all_specs()
    pairs = {
        "pop_pct_access_500m_convenience_score": "pct_access_500m_convenience_score",
        "pop_pct_access_500m_pt_osm_any_score": "pct_access_500m_pt_osm_any_score",
        "pop_pct_access_500m_public_open_space_any_score": (
            "pct_access_500m_public_open_space_any_score"
        ),
        "pop_pct_access_500m_public_open_space_large_score": (
            "pct_access_500m_public_open_space_large_score"
        ),
        "pop_pct_access_500m_pt_gtfs_any_score": "pct_access_500m_pt_gtfs_any_score",
        "pop_pct_access_500m_pt_gtfs_freq_30_score": (
            "pct_access_500m_pt_gtfs_freq_30_score"
        ),
        "pop_pct_access_500m_pt_gtfs_freq_20_score": (
            "pct_access_500m_pt_gtfs_freq_20_score"
        ),
    }
    for slug, upstream in pairs.items():
        spec = indicator_registry.get_spec(slug)
        assert spec.result_grain == "region"
        assert spec.unit == "percent_0_100"
        assert spec.valid_max == 100.0
        assert spec.inputs["cell_value"].dependency_indicator_slug == upstream
        assert spec.inputs["cell_value"].grouped_by == "region"


def test_phase2_daily_living_aggregations_chain_grid_then_region() -> None:
    """``local_daily_living`` (grid mean of sp_daily_living_score) and
    ``pop_daily_living`` (region pop-weighted mean of the grid value) close the
    daily-living 1→4→5 chain; both are unbounded indices (not percent)."""
    _all_specs()
    grid = indicator_registry.get_spec("local_daily_living")
    assert grid.result_grain == "grid_cell"
    assert grid.inputs["sp_scores"].dependency_indicator_slug == "sp_daily_living_score"
    assert grid.inputs["sp_scores"].grouped_by == "grid_cell"
    assert grid.unit == "index"
    assert grid.valid_max is None

    city = indicator_registry.get_spec("pop_daily_living")
    assert city.result_grain == "region"
    assert city.inputs["cell_value"].dependency_indicator_slug == "local_daily_living"
    assert city.inputs["cell_value"].grouped_by == "region"


# ---- grouped_by direction is correct -------------------------------


def test_family_4_groups_sample_point_results_by_grid_cell() -> None:
    _all_specs()
    for slug in (
        "pct_access_500m_fresh_food_market_score",
        "pct_access_500m_convenience_score",
        "pct_access_500m_pt_any_score",
        "pct_access_500m_public_open_space_any_score",
        "local_walkability",
    ):
        spec = indicator_registry.get_spec(slug)
        assert spec.result_grain == "grid_cell"
        sp = spec.inputs["sp_scores"]
        assert sp.input_kind == "indicator_result"
        assert sp.grouped_by == "grid_cell"


def test_family_5_groups_grid_cell_inputs_by_region() -> None:
    _all_specs()
    for slug in (
        "pop_pct_access_500m_fresh_food_market_score",
        "pop_pct_access_500m_pt_any_score",
        "pop_nh_pop_density",
        "pop_nh_intersection_density",
        "pop_walkability",
    ):
        spec = indicator_registry.get_spec(slug)
        assert spec.result_grain == "region"
        cell_value = spec.inputs["cell_value"]
        cell_pop = spec.inputs["cell_population"]
        assert cell_value.input_kind == "indicator_result"
        assert cell_value.grouped_by == "region"
        assert cell_pop.input_kind == "observation"
        assert cell_pop.grouped_by == "region"


# ---- kernel-shape sanity (no worker plumbing) ----------------------


def test_family_4_kernel_emits_per_grid_mean() -> None:
    """Family 4 kernels now receive their grouped-mean inputs as
    ``dict[parent, float]`` from the worker's SQL-pushdown path
    (declared via ``IndicatorResultInput(aggregation='mean')``);
    the kernel just emits one row per (parent, value). The
    grouped-mean math is exercised separately by
    ``test_grouped_mean_*`` in ``test_indicator_kernels.py`` and by
    ``aggregate_by_parent`` contract tests on each backend."""
    _all_specs()
    kernel = indicator_registry.get("pct_access_500m_fresh_food_market_score")
    g0, g1 = _fid("g0"), _fid("g1")
    sp_scores = {g0: 0.5, g1: 0.9}
    rows = {r.feature_id: r.value for r in kernel(None, {"sp_scores": sp_scores}, None)}
    assert rows[g0] == pytest.approx(0.5)
    assert rows[g1] == pytest.approx(0.9)


def test_family_5_kernel_emits_population_weighted_mean() -> None:
    """Family 5 kernels now consume cell_value as
    ``dict[region, weighted_mean]`` from the SQL-pushdown path
    (declared via ``IndicatorResultInput(aggregation='weighted_mean',
    weight_input='cell_population')``); the kernel just emits one row
    per (region, value). The weighted-mean math is exercised by the
    aggregate_weighted_by_parent contract on each backend."""
    _all_specs()
    kernel = indicator_registry.get("pop_walkability")
    region = _fid("R")
    rows = list(kernel(None, {"cell_value": {region: 4.0}}, None))
    assert rows[0].feature_id == region
    assert rows[0].value == pytest.approx(4.0)


# ---- contract checks -----------------------------------------------


def test_family_5_uses_year_agnostic_population_attribute_key() -> None:
    """Family 5 reads the year-agnostic ``population_total``
    attribute_key — matching the population observation key produced by RasterGridLoader.

    Year provenance lives on ``data_source.upstream_version`` (the
    GHS-POP year per the loader's parameter), not in the
    attribute_key. This keeps the catalog declaration's static
    contract aligned with the loader's static declared output, so
    the resolver's feasibility filter recognises Family 5 as
    schedulable when RasterGridLoader is in the apply chain.

    No parameters_model: a misleading ``population_year`` knob
    would let operators believe they were changing the weight year
    when the catalog declaration is the binding contract."""
    _all_specs()
    for slug in (
        "pop_pct_access_500m_fresh_food_market_score",
        "pop_pct_access_500m_pt_any_score",
        "pop_nh_pop_density",
        "pop_nh_intersection_density",
        "pop_walkability",
    ):
        spec = indicator_registry.get_spec(slug)
        assert spec.parameters_model is None, (
            f"{slug}: should not declare parameters until multi-year "
            "input attribute_keys are supported"
        )
        assert spec.inputs["cell_population"].attribute_key == "population_total", (
            f"{slug}: cell_population.attribute_key must match "
            "the population observation key; year-suffixed "
            "keys break the resolver feasibility filter."
        )


def test_family_4_5_implementation_refs_are_importable() -> None:
    """Codex round-1 (M10.4c) flagged manifest-factory closure refs.
    Verify Family 4+5 (also manifest-driven) avoid that trap."""
    _all_specs()
    family_4_5_slugs = {
        "pct_access_500m_fresh_food_market_score",
        "pct_access_500m_convenience_score",
        "pct_access_500m_pt_any_score",
        "pct_access_500m_public_open_space_any_score",
        "local_walkability",
        "pop_pct_access_500m_fresh_food_market_score",
        "pop_pct_access_500m_pt_any_score",
        "pop_nh_pop_density",
        "pop_nh_intersection_density",
        "pop_walkability",
    }
    for slug in family_4_5_slugs:
        spec = indicator_registry.get_spec(slug)
        ref = spec.implementation_ref
        module_path, _, qualname = ref.partition(":")
        module = importlib.import_module(module_path)
        obj: Any = module
        for part in qualname.split("."):
            assert hasattr(obj, part), f"{slug}: cannot resolve {ref!r}"
            obj = getattr(obj, part)
        assert callable(obj), f"{slug}: {ref!r} not callable"
