"""Tier 2 — verify the M10.6 ``__legacy`` decorator declarations.

Per ``docs/architecture/M10_LEGACY_PARITY_PLAN.md``: 19 indicators
have ``__legacy`` variants (8 Family-1 + 1 Family-3.1 cascade + 1
Family-3.2 formula + 1 Family-3.3 formula + 5 Family-4 + 3
Family-5 cascades). 7 indicators have NO ``__legacy`` variant
(``population_per_sqkm`` + Family 2 ×2 + Family 2-gc ×2 + Family
5.3/5.4) because their formula AND inputs are identical to legacy.

This file verifies the catalog matches the audit.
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
    value_json: Any | None = None
    value_type: str = "numeric"


def _fid(label: str) -> UUID:
    return UUID(int=hash(label) & ((1 << 128) - 1))


def _all_specs() -> list[Any]:
    indicator_registry._kernels.clear()  # noqa: SLF001
    import ghsci.indicators.builtins.access_scores as a
    import ghsci.indicators.builtins.access_scores_legacy as al
    import ghsci.indicators.builtins.accessibility as acc
    import ghsci.indicators.builtins.city_aggregations as cag
    import ghsci.indicators.builtins.city_aggregations_legacy as cagl
    import ghsci.indicators.builtins.composites as c
    import ghsci.indicators.builtins.composites_legacy as cl
    import ghsci.indicators.builtins.density as d
    import ghsci.indicators.builtins.grid_aggregations as ga
    import ghsci.indicators.builtins.grid_aggregations_legacy as gal
    import ghsci.indicators.builtins.population_per_sqkm as pop

    for module in (acc, a, al, c, cl, d, ga, gal, cag, cagl, pop):
        importlib.reload(module)
    return indicator_registry.all_specs()


# ---- Audit: catalog count + legacy/modern partitioning -------------


def test_total_indicator_count_after_m10_6() -> None:
    """53 = the prior 45 (26 modern + reference, 19 legacy) + 8 new
    accessibility distance producers. The 2 sample-point density metrics moved
    from density.py to accessibility.py but kept their slugs (no count change)."""
    assert len(_all_specs()) == 53


def test_exactly_19_legacy_variants() -> None:
    _all_specs()
    legacy = [s for s in indicator_registry.all_specs() if "__legacy" in s.slug]
    assert len(legacy) == 19


def test_indicators_without_legacy_variant() -> None:
    """7 indicators have NO ``__legacy`` variant per the audit:
    formula AND inputs identical to legacy."""
    _all_specs()
    expected_singular = {
        "population_per_sqkm",
        "sp_local_nh_avg_pop_density",
        "sp_local_nh_avg_intersection_density",
        "local_nh_population_density",
        "local_nh_intersection_density",
        "pop_nh_pop_density",
        "pop_nh_intersection_density",
    }
    actual_legacy = {
        s.slug.replace("__legacy", "")
        for s in indicator_registry.all_specs()
        if "__legacy" in s.slug
    }
    overlap = expected_singular & actual_legacy
    assert overlap == set(), (
        f"singular indicators {overlap!r} should NOT have __legacy variants "
        "— their formula and inputs are identical to legacy"
    )


# ---- Family 1 __legacy structure ----------------------------------


def test_family_1_legacy_eight_slugs_register() -> None:
    _all_specs()
    # The 8 Family-1 __legacy access scores. They are now ``composite`` (they
    # read the upstream distance producer via IndicatorResultInput), so filter
    # by slug shape — excluding sp_access_pt_any_score__legacy (Family 3.1).
    legacy = [
        s
        for s in indicator_registry.all_specs()
        if s.slug.startswith("sp_access_")
        and s.slug.endswith("__legacy")
        and "pt_any" not in s.slug
    ]
    assert len(legacy) == 8


def test_family_1_legacy_uses_binary_kernel() -> None:
    """All Family-1 ``__legacy`` slugs should produce only 0.0 or
    1.0 values (binary). Verified via direct kernel call."""
    _all_specs()
    kernel = indicator_registry.get("sp_access_fresh_food_market_score__legacy")
    spec = kernel.__indicator_spec__  # type: ignore[attr-defined]
    params = spec.parameters_model()
    # Slice 9 extended: Family 1 legacy kernels now consume
    # ObservationInput(projection="values_with_nulls") — the worker
    # delivers inputs["distance_m"] as dict[FeatureId, float | None].
    obs = {
        _fid("sp1"): 0.0,
        _fid("sp2"): 499.0,
        _fid("sp3"): 500.0,
        _fid("sp4"): 501.0,
        _fid("sp5"): 1500.0,
    }
    rows = list(kernel(None, {"distance_m": obs}, params))
    values = [r.value for r in rows]
    # All values must be 0 or 1 — binary.
    assert all(v in (0.0, 1.0) for v in values)
    # Exact assignments per d ≤ 500 rule:
    assert values == [1.0, 1.0, 1.0, 0.0, 0.0]


def test_family_1_legacy_all_null_column_emits_quality_flag_null() -> None:
    """Codex M10.6.1 round-1 finding: when the entire input
    distance column is null (e.g. a city with no GTFS feed for
    sp_access_pt_gtfs_*_score__legacy), legacy pandas resets the
    score column to NaN. v2 must NOT silently emit 0.0 (false
    zeros propagate to grid + city aggregations).

    The kernel must materialize the input, detect all-null
    state, and emit value=None + quality_flag='null' per row.
    """
    _all_specs()
    kernel = indicator_registry.get("sp_access_pt_gtfs_freq_20_score__legacy")
    spec = kernel.__indicator_spec__  # type: ignore[attr-defined]
    params = spec.parameters_model()
    # All-null distance column.
    obs = {
        _fid("sp1"): None,
        _fid("sp2"): None,
        _fid("sp3"): None,
    }
    rows = list(kernel(None, {"distance_m": obs}, params))
    assert len(rows) == 3
    for r in rows:
        assert r.value is None
        assert r.quality_flag == "null"


def test_family_1_legacy_all_inf_column_emits_zeros_not_null() -> None:
    """Codex M10.6.1 round-2 finding: pandas .isnull() classifies
    only None/NaN as null; ±Inf is non-null. An all-Inf column
    represents corrupted distance values, not missing data — must
    fall through to per-row binary_access_score (which fails closed
    to 0), NOT the all-null → quality_flag='null' branch.

    Without this distinction, distance-computation corruption
    (rare but real) would be silently re-classified as missing
    data, masking the upstream bug.
    """
    _all_specs()
    kernel = indicator_registry.get("sp_access_fresh_food_market_score__legacy")
    spec = kernel.__indicator_spec__  # type: ignore[attr-defined]
    params = spec.parameters_model()
    obs = {
        _fid("sp1"): float("inf"),
        _fid("sp2"): float("inf"),
        _fid("sp3"): float("-inf"),
    }
    rows = list(kernel(None, {"distance_m": obs}, params))
    # All values must be 0.0 (corruption → fail-closed), NOT None.
    for r in rows:
        assert r.value == 0.0
        assert r.quality_flag == "ok"


def test_family_1_legacy_mixed_null_and_inf_emits_per_row_scores() -> None:
    """A column with mixed None and ±Inf values is non-null overall
    (per pandas .isnull().all() = False because Inf is non-null),
    so per-row scoring applies. Each None → 0 (pandas fillna),
    each Inf → 0 (corruption fail-closed)."""
    _all_specs()
    kernel = indicator_registry.get("sp_access_fresh_food_market_score__legacy")
    spec = kernel.__indicator_spec__  # type: ignore[attr-defined]
    params = spec.parameters_model()
    obs = {
        _fid("sp1"): None,  # null → 0
        _fid("sp2"): float("inf"),  # corruption → 0
        _fid("sp3"): 100.0,  # < 500 → 1
    }
    rows = list(kernel(None, {"distance_m": obs}, params))
    values = [r.value for r in rows]
    assert values == [0.0, 0.0, 1.0]
    for r in rows:
        assert r.quality_flag == "ok"  # NOT 'null' — column is not all-null


def test_family_1_legacy_partial_null_column_emits_zero_for_nulls() -> None:
    """When at least one distance is finite, per-row scoring
    applies: None → 0 (matches pandas .fillna(False)), finite
    distance → binary 0/1."""
    _all_specs()
    kernel = indicator_registry.get("sp_access_fresh_food_market_score__legacy")
    spec = kernel.__indicator_spec__  # type: ignore[attr-defined]
    params = spec.parameters_model()
    obs = {
        _fid("sp1"): None,  # null → 0
        _fid("sp2"): 200.0,  # within threshold → 1
        _fid("sp3"): 600.0,  # beyond threshold → 0
    }
    rows = list(kernel(None, {"distance_m": obs}, params))
    values = [r.value for r in rows]
    assert values == [0.0, 1.0, 0.0]
    # Quality flags should default ('ok'), not 'null'.
    for r in rows:
        assert r.quality_flag == "ok"


def test_family_1_legacy_pinned_unit() -> None:
    """Legacy unit = 'score_0_or_1' (distinct from modern's 'score_0_1'
    to surface the discrete-vs-continuous distinction)."""
    _all_specs()
    for slug in (
        "sp_access_fresh_food_market_score__legacy",
        "sp_access_pt_gtfs_freq_20_score__legacy",
    ):
        spec = indicator_registry.get_spec(slug)
        assert spec.unit == "score_0_or_1"


# ---- Family 3 __legacy structure ----------------------------------


def test_family_3_legacy_three_slugs_register() -> None:
    _all_specs()
    expected = {
        "sp_access_pt_any_score__legacy",
        "sp_daily_living_score__legacy",
        "sp_walkability_index__legacy",
    }
    actual = {s.slug for s in indicator_registry.all_specs() if s.slug in expected}
    assert actual == expected


def test_family_3_2_legacy_sums_three_binary_components() -> None:
    """Range 0–3 (sum of 3 binary values)."""
    _all_specs()
    spec = indicator_registry.get_spec("sp_daily_living_score__legacy")
    assert spec.valid_min == 0.0
    assert spec.valid_max == 3.0
    assert spec.unit == "count_0_to_3"
    # Inputs: exactly 3 components, all reading from __legacy upstreams.
    expected_inputs = {"fresh_food_market", "convenience", "pt_any"}
    assert set(spec.inputs) == expected_inputs
    for _alias, inp in spec.inputs.items():
        assert inp.input_kind == "indicator_result"
        assert inp.dependency_indicator_slug.endswith("__legacy")


def test_family_3_3_legacy_uses_within_city_z_sum() -> None:
    """No external benchmark — kernel computes mean/sd from input."""
    _all_specs()
    spec = indicator_registry.get_spec("sp_walkability_index__legacy")
    # Three IndicatorResultInput components only — no benchmark
    # ObservationInput (modern variant has one).
    input_kinds = {alias: inp.input_kind for alias, inp in spec.inputs.items()}
    assert all(kind == "indicator_result" for kind in input_kinds.values())
    # Daily living component reads from the __legacy upstream
    # (sum-of-3); pop_density / intersection_density read from
    # the singular Family-2 indicators (no divergence).
    deps = {alias: inp.dependency_indicator_slug for alias, inp in spec.inputs.items()}
    assert deps["daily_living"] == "sp_daily_living_score__legacy"
    assert deps["pop_density"] == "sp_local_nh_avg_pop_density"  # singular
    assert deps["intersection_density"] == "sp_local_nh_avg_intersection_density"


# ---- Family 4 __legacy structure (×100 scaling) -------------------


def test_family_4_legacy_pct_indicators_scale_to_percent() -> None:
    """Legacy pct_access_* slugs multiply by 100 → range [0, 100],
    unit='percent_0_100'."""
    _all_specs()
    for slug in (
        "pct_access_500m_fresh_food_market_score__legacy",
        "pct_access_500m_convenience_score__legacy",
        "pct_access_500m_pt_any_score__legacy",
        "pct_access_500m_public_open_space_any_score__legacy",
    ):
        spec = indicator_registry.get_spec(slug)
        assert spec.unit == "percent_0_100"
        assert spec.valid_max == 100.0
        # Input reads from __legacy Family-1 upstream.
        sp_input = spec.inputs["sp_scores"]
        assert sp_input.dependency_indicator_slug.endswith("__legacy")
        assert sp_input.grouped_by == "grid_cell"


def test_family_4_legacy_walkability_unscaled() -> None:
    """local_walkability__legacy is NOT × 100 — z-score sum stays
    unbounded (matches legacy code's column-prefix filter)."""
    _all_specs()
    spec = indicator_registry.get_spec("local_walkability__legacy")
    assert spec.unit == "z_score_sum"
    assert spec.valid_max is None
    assert (
        spec.inputs["sp_scores"].dependency_indicator_slug
        == "sp_walkability_index__legacy"
    )


def test_family_4_legacy_kernel_actually_scales() -> None:
    """Kernel-shape sanity: mean(0.4, 0.6) × 100 = 50.0 for legacy
    pct slug; 0.5 (no scaling) for legacy walkability."""
    _all_specs()
    g0 = _fid("g0")
    pct_kernel = indicator_registry.get(
        "pct_access_500m_fresh_food_market_score__legacy"
    )
    walk_kernel = indicator_registry.get("local_walkability__legacy")
    sp = (_fid("sp0"), _fid("sp1"))
    grouped = {g0: [_Row(sp[0], 0.4), _Row(sp[1], 0.6)]}
    pct_rows = list(pct_kernel(None, {"sp_scores": grouped}, None))
    walk_rows = list(walk_kernel(None, {"sp_scores": grouped}, None))
    assert pct_rows[0].value == pytest.approx(50.0)
    assert walk_rows[0].value == pytest.approx(0.5)


# ---- Family 5 __legacy structure (3 of 5) -------------------------


def test_family_5_legacy_only_three_slugs() -> None:
    """Per audit: 5.1, 5.2, 5.5 need __legacy (cascade); 5.3, 5.4 do
    not (their upstream chain has no divergence)."""
    _all_specs()
    family_5_legacy = {
        s.slug
        for s in indicator_registry.all_specs()
        if s.slug.startswith("pop_") and s.slug.endswith("__legacy")
    }
    assert family_5_legacy == {
        "pop_pct_access_500m_fresh_food_market_score__legacy",
        "pop_pct_access_500m_pt_any_score__legacy",
        "pop_walkability__legacy",
    }


def test_family_5_legacy_chains_to_family_4_legacy() -> None:
    """Family 5 legacy reads from Family 4 legacy (the cascade
    rule). Verifies the chain."""
    _all_specs()
    pairs = {
        "pop_pct_access_500m_fresh_food_market_score__legacy": "pct_access_500m_fresh_food_market_score__legacy",
        "pop_pct_access_500m_pt_any_score__legacy": "pct_access_500m_pt_any_score__legacy",
        "pop_walkability__legacy": "local_walkability__legacy",
    }
    for slug, expected_upstream in pairs.items():
        spec = indicator_registry.get_spec(slug)
        assert spec.inputs["cell_value"].dependency_indicator_slug == expected_upstream


# ---- implementation_ref resolvability across legacy ---------------


def test_every_legacy_implementation_ref_resolves() -> None:
    """Same regression check as M10.4c for the new __legacy slugs."""
    _all_specs()
    for spec in indicator_registry.all_specs():
        if "__legacy" not in spec.slug:
            continue
        ref = spec.implementation_ref
        module_path, _, qualname = ref.partition(":")
        module = importlib.import_module(module_path)
        obj: Any = module
        for part in qualname.split("."):
            assert hasattr(obj, part), (
                f"{spec.slug}: cannot resolve implementation_ref={ref!r}"
            )
            obj = getattr(obj, part)
        assert callable(obj), f"{spec.slug}: {ref!r} not callable"
