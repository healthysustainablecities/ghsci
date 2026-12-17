"""Tier 1 / 2 — verify M10.4c decorators register correctly and
their kernels delegate to the shared helpers in ``_kernels.py``.

These tests don't exercise the worker (that's covered by
``test_indicator_worker_m10_4a.py``) — they verify each decorator
declaration is well-formed and the per-decorator kernel returns
the helper's output unchanged for representative inputs.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.unit

_CTX = SimpleNamespace(methodology=resolve_methodology("legacy_v0"))


def _rows(batch: Any) -> list[Any]:
    """A batch's elements as rows (``feature_id``, ``value``)."""
    return [
        SimpleNamespace(feature_id=fid, value=value)
        for fid, value in zip(batch.feature_ids, batch.values, strict=True)
    ]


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


def _all_slugs() -> set[str]:
    # Force a fresh import that re-registers the builtins (the
    # autouse fixture wipes them between tests).
    indicator_registry._kernels.clear()  # noqa: SLF001
    import importlib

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
    return {s.slug for s in indicator_registry.all_specs()}


# The 5 Family-1 access scores (sp_access_*_score) excluding the Family-3
# sp_access_pt_any_score composite that shares the prefix. They are now
# ``composite`` (they read the upstream distance producer via
# IndicatorResultInput), so they can't be filtered by computation_kind.
_FAMILY_1_SLUGS = frozenset(
    {
        "sp_access_fresh_food_market_score",
        "sp_access_convenience_score",
        "sp_access_pt_osm_any_score",
        "sp_access_public_open_space_any_score",
        "sp_access_pt_gtfs_any_score",
        "sp_access_public_open_space_large_score",
        "sp_access_pt_gtfs_freq_30_score",
        "sp_access_pt_gtfs_freq_20_score",
    }
)


# ---- registration coverage -----------------------------------------


def test_family_1_registers_eight_access_scores() -> None:
    _all_slugs()
    slugs = {s.slug for s in indicator_registry.all_specs()}
    assert _FAMILY_1_SLUGS <= slugs, sorted(_FAMILY_1_SLUGS - slugs)
    assert "sp_access_fresh_food_market_score" in slugs
    assert "sp_access_pt_gtfs_any_score" in slugs


def test_family_2_and_2gc_register_four_density_indicators() -> None:
    slugs = _all_slugs()
    assert "sp_local_nh_avg_pop_density" in slugs
    assert "sp_local_nh_avg_intersection_density" in slugs
    assert "local_nh_population_density" in slugs
    assert "local_nh_intersection_density" in slugs


def test_family_3_registers_three_composites() -> None:
    slugs = _all_slugs()
    assert "sp_access_pt_any_score" in slugs
    assert "sp_daily_living_score" in slugs
    assert "sp_walkability_index" in slugs


def test_total_v1_indicator_count_after_accessibility_producers() -> None:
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
    slugs = _all_slugs()
    assert len(slugs) == 156


# ---- kernel-shape sanity (no worker plumbing) -----------------------


def test_family_1_kernel_yields_score_per_observation() -> None:
    _all_slugs()  # ensure registry populated
    kernel = indicator_registry.get("sp_access_fresh_food_market_score")
    spec = kernel.__indicator_spec__  # type: ignore[attr-defined]
    # Build the params Pydantic model the worker would have built.
    params = spec.parameters_model() if spec.parameters_model else None
    # Slice 9: Family 1 kernels consume ObservationInput(projection="values")
    # — the worker delivers inputs["distance_m"] as dict[FeatureId, float].
    inputs = {
        "distance_m": {
            _fid("sp1"): 0.0,
            _fid("sp2"): 500.0,
            _fid("sp3"): 1000.0,
        }
    }
    rows = _rows(kernel(_CTX, inputs, params))
    assert len(rows) == 3
    # Default scoring="binary", threshold_m=500 (legacy v0 parity): 1 if
    # d ≤ 500 else 0. (soft_threshold is opt-in; see AccessScoreParams.)
    assert rows[0].value == pytest.approx(1.0)  # d=0
    assert rows[1].value == pytest.approx(1.0)  # d=500 (== threshold, ≤)
    assert rows[2].value == pytest.approx(0.0)  # d=1000


def test_family_3_pt_any_takes_max_of_osm_and_gtfs() -> None:
    _all_slugs()
    kernel = indicator_registry.get("sp_access_pt_any_score")
    inputs = {
        "osm": [_Row(_fid("sp1"), 0.3)],
        "gtfs": [_Row(_fid("sp1"), 0.8)],
    }
    rows = _rows(kernel(None, inputs, None))
    assert rows[0].value == 0.8


def test_family_3_daily_living_default_sum_of_three_components() -> None:
    _all_slugs()
    kernel = indicator_registry.get("sp_daily_living_score")
    spec = kernel.__indicator_spec__  # type: ignore[attr-defined]
    params = spec.parameters_model()  # default formula="sum" (published v0 method)
    inputs = {
        "fresh_food_market": [_Row(_fid("sp"), 1.0)],
        "convenience": [_Row(_fid("sp"), 0.0)],
        "pt_any": [_Row(_fid("sp"), 1.0)],
        "public_open_space_any": [_Row(_fid("sp"), 0.0)],
    }
    rows = _rows(kernel(_CTX, inputs, params))
    # "sum" default: fresh_food_market + convenience + pt_any = 1 + 0 + 1 = 2
    # (public_open_space_any + weights are ignored under "sum"; range 0–3).
    assert rows[0].value == pytest.approx(2.0)


def test_family_3_walkability_uses_component_aliases_default() -> None:
    """End-to-end at the kernel level — verify the decorator wires
    component_aliases through correctly. Uses the default
    same-named mapping."""
    _all_slugs()
    kernel = indicator_registry.get("sp_walkability_index")
    spec = kernel.__indicator_spec__  # type: ignore[attr-defined]
    # reference="benchmark": z vs the supplied 25-city reference (the default
    # "within_city" would z a single point against its own mean/sd → 0).
    params = spec.parameters_model(reference="benchmark")
    inputs = {
        "pop_density": [_Row(_fid("sp"), 12.0)],
        "intersection_density": [_Row(_fid("sp"), 140.0)],
        "daily_living": [_Row(_fid("sp"), 0.7)],
        "benchmark": [
            _Row(
                feature_id=_fid("b"),
                value_numeric=None,
                value_type="object",
                value_json={
                    "pop_density": {"mean": 10.0, "sd": 2.0},
                    "intersection_density": {"mean": 100.0, "sd": 20.0},
                    "daily_living": {"mean": 0.5, "sd": 0.1},
                },
            ),
        ],
    }
    rows = _rows(kernel(None, inputs, params))
    # z = (12-10)/2 + (140-100)/20 + (0.7-0.5)/0.1 = 1+2+2 = 5
    assert rows[0].value == pytest.approx(5.0)


# ---- decorator metadata correctness ---------------------------------


def test_family_1_specs_use_access_score_params() -> None:
    """Every Family-1 indicator should carry AccessScoreParams as
    its parameters model — that's the contract the worker uses to
    materialize per-call params."""
    from ghsci.indicators.builtins._params import AccessScoreParams

    _all_slugs()
    family_1_specs = [
        s for s in indicator_registry.all_specs() if s.slug in _FAMILY_1_SLUGS
    ]
    assert len(family_1_specs) == 8
    for spec in family_1_specs:
        assert spec.parameters_model is AccessScoreParams, spec.slug


def test_family_3_3_walkability_uses_walkability_params() -> None:
    from ghsci.indicators.builtins._params import WalkabilityParams

    _all_slugs()
    spec = indicator_registry.get_spec("sp_walkability_index")
    assert spec.parameters_model is WalkabilityParams


def test_family_3_2_daily_living_uses_daily_living_params() -> None:
    from ghsci.indicators.builtins._params import DailyLivingParams

    _all_slugs()
    spec = indicator_registry.get_spec("sp_daily_living_score")
    assert spec.parameters_model is DailyLivingParams


def test_all_family_3_indicators_are_composite_kind() -> None:
    _all_slugs()
    for slug in (
        "sp_access_pt_any_score",
        "sp_daily_living_score",
        "sp_walkability_index",
    ):
        assert indicator_registry.get_spec(slug).computation_kind == "composite"


def test_family_2gc_indicators_aggregate_sample_point_counterparts() -> None:
    """Family 2-gc was realigned (M10 follow-up #1) from broken
    pass-through-of-non-existent-grid-cell-observation to
    Family-4-style aggregation: per-grid-cell mean of the
    sample-point counterpart, via
    ``IndicatorResultInput(grouped_by='grid_cell')``.

    This matches v0's actual behavior + closes the silent
    schedulability gap where neither
    ``population_per_sqkm`` nor
    ``intersection_density_per_sqkm`` was produced by any loader.
    """
    _all_slugs()
    expected_upstream = {
        "local_nh_population_density": "sp_local_nh_avg_pop_density",
        "local_nh_intersection_density": "sp_local_nh_avg_intersection_density",
    }
    for slug, upstream in expected_upstream.items():
        spec = indicator_registry.get_spec(slug)
        assert spec.result_grain == "grid_cell"
        assert spec.computation_kind == "composite"
        sp_density = spec.inputs["sp_density"]
        assert sp_density.input_kind == "indicator_result"
        assert sp_density.dependency_indicator_slug == upstream
        assert sp_density.grouped_by == "grid_cell"


# ---- implementation_ref resolvability (round-1 codex finding) -------


def test_every_spec_implementation_ref_resolves_to_a_callable() -> None:
    """Every registered indicator's ``implementation_ref`` (the
    dotted ``module:qualname`` the decorator stamps on the spec)
    must point at an importable callable. Without this, the catalog
    projection cannot round-trip — a downstream consumer that reads
    ``indicator_definition.implementation_ref`` from the synced
    table and tries to resolve the kernel will fail.

    This catches the manifest-factory closure trap: a kernel
    defined inside a factory function ends up with a qualname like
    ``_make.<locals>._kernel`` that ``getattr`` cannot resolve from
    the module.
    """
    import importlib

    _all_slugs()
    for spec in indicator_registry.all_specs():
        ref = spec.implementation_ref
        module_path, _, qualname = ref.partition(":")
        assert module_path and qualname, (
            f"indicator {spec.slug!r}: malformed implementation_ref={ref!r}"
        )
        module = importlib.import_module(module_path)
        # Walk the qualname dotted path (single-level for the v1
        # catalog; nested would still resolve via getattr chain).
        obj: Any = module
        for part in qualname.split("."):
            assert hasattr(obj, part), (
                f"indicator {spec.slug!r}: implementation_ref={ref!r} "
                f"is not importable — {part!r} not found on "
                f"{getattr(obj, '__name__', obj)!r}"
            )
            obj = getattr(obj, part)
        assert callable(obj), (
            f"indicator {spec.slug!r}: implementation_ref={ref!r} "
            f"resolved to non-callable {obj!r}"
        )
