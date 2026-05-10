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
    import ghsci.indicators.builtins.city_aggregations as city_aggs
    import ghsci.indicators.builtins.composites as composites
    import ghsci.indicators.builtins.density as density
    import ghsci.indicators.builtins.grid_aggregations as grid_aggs
    import ghsci.indicators.builtins.population_per_sqkm as population

    for module in (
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


def test_total_v1_indicator_count_is_26_after_4d() -> None:
    """26 = catalog 25 + population_per_sqkm reference."""
    assert len(_all_specs()) == 26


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
    _all_specs()
    kernel = indicator_registry.get("pct_access_500m_fresh_food_market_score")
    g0, g1 = _fid("g0"), _fid("g1")
    sp = (_fid("sp0"), _fid("sp1"), _fid("sp2"), _fid("sp3"))
    grouped = {
        g0: [_Row(sp[0], 0.4), _Row(sp[1], 0.6)],
        g1: [_Row(sp[2], 0.8), _Row(sp[3], 1.0)],
    }
    rows = {r.feature_id: r.value for r in kernel(None, {"sp_scores": grouped}, None)}
    assert rows[g0] == pytest.approx(0.5)
    assert rows[g1] == pytest.approx(0.9)


def test_family_5_kernel_emits_population_weighted_mean() -> None:
    _all_specs()
    kernel = indicator_registry.get("pop_walkability")
    region = _fid("R")
    g0, g1 = _fid("g0"), _fid("g1")
    cell_value = {region: [_Row(g0, 1.0), _Row(g1, 5.0)]}
    cell_population = {region: [_Row(g0, 100.0), _Row(g1, 300.0)]}
    rows = list(
        kernel(
            None,
            {"cell_value": cell_value, "cell_population": cell_population},
            None,
        )
    )
    # (1*100 + 5*300) / (100+300) = 1600/400 = 4.0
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
