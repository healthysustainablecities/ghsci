"""Tier 1 / 2 — verify M10.4d decorators (Family 4 + 5) register
correctly with the right grouping primitives wired up.

The full end-to-end exercising of grouped_by + closure walks lives
in ``test_indicator_worker_m10_4a.py``; here we just check the
decorator metadata and the per-indicator kernel shape.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator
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
