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
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators.methodology import resolve_methodology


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
    import ghsci.indicators.builtins._rollups as rollups
    import ghsci.indicators.builtins.access_scores as access_scores
    import ghsci.indicators.builtins.accessibility as accessibility
    import ghsci.indicators.builtins.city_profile as city_profile
    import ghsci.indicators.builtins.composites as composites
    import ghsci.indicators.builtins.green_space as green_space
    import ghsci.indicators.builtins.grid_accessibility as grid_accessibility
    import ghsci.indicators.builtins.urban_heat as urban_heat

    for module in (
        accessibility,
        access_scores,
        composites,
        grid_accessibility,
        rollups,
        city_profile,
        green_space,
        urban_heat,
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
    """Nine direct grid scores replace nine sample-to-grid access rollups;
    legacy-parity steps add the grid ``all_cities_walkability`` (S5.1) and the
    two walking-threshold flags (S5.3) and the above-the-25-city-median flag
    (S5.2), each with its regional share; the sample-point distances and scores for
    large open space and the two frequent-service stop sets are back (S2.6); the grid
    cell's area and population come back as indicators (S3.6), and the plain regional
    mean of four grid indicators joins their population-weighted one (S4.2); the three
    published terms of ``all_cities_walkability`` and the below-the-median flag with its
    regional share join them (G1). The city profile (the grid cell's area and
    population with the density, the region covariates and the destination summaries)
    now registers from one module, ``city_profile``, so the reload covers its nine
    covariates and 36 destination summaries (since retired) too: 66 + 9 + 36 = 111; green space
    adds its access family (4) and green cover at grid and region (2): 117; urban heat
    adds its 16 grid indicators and 15 of them at the region: 148. The share of
    people with a heat index adds its grid flag and its regional share: 150.
    The chain above stops at 150 and the test asserted 152 before the destination
    changes (two indicators are not itemised in it). Retiring the 36 destination
    summaries (G2) and routing the six food & drink categories (+24: distance, score,
    grid score and regional share each) gives 152 - 36 + 24 = 140. The walking distance
    per grid cell (``grid_distance_<key>_m``, the 15 routed destinations and
    ``pt_any``) adds 16: 156."""
    assert len(_all_specs()) == 156


# ---- Phase 2 grid/city promotions ----------------------------------


def test_phase2_grid_promotions_register_as_scores() -> None:
    """Grid access scores own their feature inputs and routing directly, and
    register as per-cell scores — not percentages (that phrasing belongs to
    the regional population-share rollups)."""
    _all_specs()
    for slug in (
        "pct_access_500m_pt_osm_any_score",
        "pct_access_500m_public_open_space_large_score",
        "pct_access_500m_pt_gtfs_any_score",
        "pct_access_500m_pt_gtfs_freq_30_score",
        "pct_access_500m_pt_gtfs_freq_20_score",
    ):
        spec = indicator_registry.get_spec(slug)
        assert spec.result_grain == "grid_cell"
        assert spec.unit == "score_0_100"
        assert spec.valid_max == 100.0
        # ``sample_points`` is the optional all-origins support (methodology
        # v1); it carries no population and never gates schedulability.
        assert set(spec.inputs) == {
            "network",
            "grid_cells",
            "regions",
            "destinations",
            "sample_points",
        }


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


def test_grid_accessibility_is_direct_at_grid_grain() -> None:
    _all_specs()
    for slug in (
        "pct_access_500m_fresh_food_market_score",
        "pct_access_500m_convenience_score",
        "pct_access_500m_public_open_space_any_score",
    ):
        spec = indicator_registry.get_spec(slug)
        assert spec.result_grain == "grid_cell"
        assert spec.inputs["grid_cells"].input_kind == "feature"

    pt_any = indicator_registry.get_spec("pct_access_500m_pt_any_score")
    assert pt_any.result_grain == "grid_cell"
    assert pt_any.inputs["osm"].grouped_by is None

    walkability = indicator_registry.get_spec("local_walkability")
    assert walkability.inputs["sp_scores"].grouped_by == "grid_cell"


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


def test_family_5_kernel_emits_population_weighted_mean() -> None:
    """Family 5 kernels now consume cell_value as
    ``dict[region, weighted_mean]`` from the input resolver
    (declared via ``IndicatorResultInput(aggregation='weighted_mean',
    weight_input='cell_population')``); the kernel just emits one row
    per (region, value). The weighted-mean math is tested in
    ``test_indicator_kernels.py``."""
    _all_specs()
    kernel = indicator_registry.get("pop_walkability")
    region = _fid("R")
    ctx = SimpleNamespace(methodology=resolve_methodology("legacy_v0"))
    rows = list(kernel(ctx, {"cell_value": {region: 4.0}}, None))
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
