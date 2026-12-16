"""Tier 2 unit tests for the shared kernel helpers.

Per ``docs/architecture/M10_INDICATOR_DESIGN.md`` §5: each helper
is verified against hand-computed expected values. No I/O, no
backend — pure-functional tests.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from ghsci.indicators.builtins._kernels import (
    element_wise_max,
    element_wise_weighted_mean,
    grouped_mean,
    grouped_population_weighted_mean,
    soft_threshold_score,
    z_score_sum_against_benchmark,
)
from ghsci.indicators.builtins._params import (
    AccessScoreParams,
    DailyLivingParams,
    WalkabilityParams,
)
from ghsci.storage.errors import PreconditionFailedError


@dataclass
class _Row:
    """Lightweight stand-in for ObservationRow / IndicatorResultRow.
    Has the attributes the kernels need."""

    feature_id: Any
    value_numeric: float | None
    attribute_key: str = ""
    value_json: Any | None = None
    value_type: str = "numeric"


def _fid(label: str) -> UUID:
    return UUID(int=hash(label) & ((1 << 128) - 1))


# ---- soft_threshold_score (Pattern A) -------------------------------


def test_soft_threshold_at_zero_distance_is_near_one() -> None:
    s = soft_threshold_score(0.0, threshold_m=500, slope=5.0)
    assert s == pytest.approx(1.0 / (1.0 + math.exp(-5.0)), rel=1e-9)
    assert s > 0.99


def test_soft_threshold_at_threshold_is_half() -> None:
    s = soft_threshold_score(500.0, threshold_m=500, slope=5.0)
    assert s == pytest.approx(0.5, rel=1e-9)


def test_soft_threshold_at_double_threshold_decays() -> None:
    s = soft_threshold_score(1000.0, threshold_m=500, slope=5.0)
    # exp(5 * (1000-500)/500) = exp(5) ≈ 148.41 → 1/(1+148.41) ≈ 0.0067
    assert s == pytest.approx(1.0 / (1.0 + math.exp(5.0)), rel=1e-9)
    assert s < 0.01


def test_soft_threshold_none_distance_returns_zero() -> None:
    assert soft_threshold_score(None, threshold_m=500, slope=5.0) == 0.0


def test_soft_threshold_nan_distance_returns_zero() -> None:
    assert soft_threshold_score(math.nan, threshold_m=500, slope=5.0) == 0.0


def test_soft_threshold_extreme_distance_does_not_overflow() -> None:
    # exponent would be 5 * (1e9 - 500)/500 ~ 1e7 — math.exp would
    # overflow without the clamp.
    assert soft_threshold_score(1e9, threshold_m=500, slope=5.0) == 0.0


def test_soft_threshold_positive_inf_returns_zero() -> None:
    # +Inf distance: feature is infinitely far → unreachable.
    assert soft_threshold_score(float("inf"), threshold_m=500, slope=5.0) == 0.0


def test_soft_threshold_negative_inf_returns_zero() -> None:
    # -Inf distance is corrupted data; without an explicit guard
    # it would silently yield 1.0 (full access) — the worst possible
    # failure mode. Must return 0.0.
    assert soft_threshold_score(float("-inf"), threshold_m=500, slope=5.0) == 0.0


def test_soft_threshold_finite_negative_distance_returns_zero() -> None:
    # Distance is physically non-negative. A corrupted negative value
    # (e.g. -1e9) would otherwise drive the logistic formula to ~1.0
    # — full access. Must fail closed instead.
    assert soft_threshold_score(-1e9, threshold_m=500, slope=5.0) == 0.0
    assert soft_threshold_score(-100.0, threshold_m=500, slope=5.0) == 0.0
    # Boundary: 0.0 is still valid (peak access).
    assert soft_threshold_score(0.0, threshold_m=500, slope=5.0) > 0.99


def _rows(batch: Any) -> list[Any]:
    """A batch's elements as rows (``feature_id``, ``value``)."""
    return [
        SimpleNamespace(feature_id=fid, value=value)
        for fid, value in zip(batch.feature_ids, batch.values, strict=True)
    ]


# ---- element_wise_max (Pattern C-max) -------------------------------


def test_element_wise_max_picks_per_feature_max() -> None:
    # Family 3.1 mirror: each feature has osm + gtfs scores; result = max.
    inputs = {
        "osm": [
            _Row(feature_id=_fid("sp1"), value_numeric=0.4),
            _Row(feature_id=_fid("sp2"), value_numeric=0.9),
        ],
        "gtfs": [
            _Row(feature_id=_fid("sp1"), value_numeric=0.7),
            _Row(feature_id=_fid("sp2"), value_numeric=0.1),
        ],
    }
    rows = {r.feature_id: r.value for r in _rows(element_wise_max(inputs))}
    assert rows[_fid("sp1")] == 0.7
    assert rows[_fid("sp2")] == 0.9


def test_element_wise_max_drops_features_missing_an_input() -> None:
    inputs = {
        "osm": [
            _Row(feature_id=_fid("sp1"), value_numeric=0.4),
            _Row(feature_id=_fid("sp2"), value_numeric=0.9),
        ],
        "gtfs": [
            _Row(feature_id=_fid("sp1"), value_numeric=0.7),
            # sp2 missing here
        ],
    }
    rows = _rows(element_wise_max(inputs))
    assert len(rows) == 1
    assert rows[0].feature_id == _fid("sp1")


# ---- element_wise_weighted_mean (Pattern C-mean) --------------------


def test_element_wise_weighted_mean_default_equal_weights() -> None:
    # 4 components, equal weights: result = simple mean
    inputs = {
        f"c{i}": [_Row(feature_id=_fid("sp1"), value_numeric=float(i + 1))]
        for i in range(4)
    }
    weights = {a: 1.0 for a in inputs}
    rows = _rows(element_wise_weighted_mean(inputs, weights=weights))
    assert len(rows) == 1
    # mean(1, 2, 3, 4) = 2.5
    assert rows[0].value == pytest.approx(2.5)


def test_element_wise_weighted_mean_unequal_weights() -> None:
    inputs = {
        "a": [_Row(feature_id=_fid("sp1"), value_numeric=10.0)],
        "b": [_Row(feature_id=_fid("sp1"), value_numeric=20.0)],
    }
    weights = {"a": 1.0, "b": 3.0}
    # (1*10 + 3*20) / (1+3) = 70/4 = 17.5
    rows = _rows(element_wise_weighted_mean(inputs, weights=weights))
    assert rows[0].value == pytest.approx(17.5)


def test_element_wise_weighted_mean_rejects_mismatched_weights() -> None:
    inputs = {"a": [], "b": []}
    with pytest.raises(ValueError, match="weights keys"):
        list(element_wise_weighted_mean(inputs, weights={"a": 1.0}))


def test_element_wise_weighted_mean_rejects_negative_weight() -> None:
    inputs = {"a": [], "b": []}
    with pytest.raises(ValueError, match="non-negative"):
        list(element_wise_weighted_mean(inputs, weights={"a": 1.0, "b": -0.5}))


def test_element_wise_weighted_mean_rejects_zero_total_weight() -> None:
    inputs = {"a": [], "b": []}
    with pytest.raises(ValueError, match="positive"):
        list(element_wise_weighted_mean(inputs, weights={"a": 0.0, "b": 0.0}))


# ---- z_score_sum_against_benchmark (Pattern D) ----------------------


def _benchmark_row(value_json: dict[str, Any]) -> _Row:
    """Single composite benchmark observation row carrying
    ``value_type='object'``, ``value_json={component: {mean, sd}}``."""
    return _Row(
        feature_id=_fid("benchmark"),
        value_numeric=None,
        value_type="object",
        value_json=value_json,
    )


def test_z_score_sum_against_benchmark_basic() -> None:
    # Walkability mirror: 3 components, each z-scored against
    # benchmark, summed.
    inputs = {
        "pop_density": [_Row(feature_id=_fid("sp1"), value_numeric=12.0)],
        "inter_density": [_Row(feature_id=_fid("sp1"), value_numeric=140.0)],
        "daily_living": [_Row(feature_id=_fid("sp1"), value_numeric=0.7)],
    }
    benchmark = [
        _benchmark_row(
            {
                "pop_density": {"mean": 10.0, "sd": 2.0},
                "inter_density": {"mean": 100.0, "sd": 20.0},
                "daily_living": {"mean": 0.5, "sd": 0.1},
            }
        )
    ]
    component_aliases = {
        "pop_density": "pop_density",
        "inter_density": "inter_density",
        "daily_living": "daily_living",
    }
    rows = _rows(
        z_score_sum_against_benchmark(
            inputs,
            benchmark_obs=benchmark,
            component_aliases=component_aliases,
        )
    )
    # z = (12-10)/2 + (140-100)/20 + (0.7-0.5)/0.1 = 1 + 2 + 2 = 5
    assert rows[0].value == pytest.approx(5.0)


def test_z_score_sum_indirect_alias_lookup() -> None:
    """Decoupling component name from input alias: benchmark looked
    up by 'pop_density' but kernel reads 'pd_input' alias rows."""
    inputs = {"pd_input": [_Row(feature_id=_fid("sp1"), value_numeric=12.0)]}
    benchmark = [_benchmark_row({"pop_density": {"mean": 10.0, "sd": 2.0}})]
    rows = _rows(
        z_score_sum_against_benchmark(
            inputs,
            benchmark_obs=benchmark,
            component_aliases={"pop_density": "pd_input"},
        )
    )
    assert rows[0].value == pytest.approx(1.0)


def test_z_score_sum_rejects_missing_benchmark_component() -> None:
    inputs = {
        "a": [_Row(_fid("sp"), 1.0)],
        "b": [_Row(_fid("sp"), 1.0)],
    }
    benchmark = [_benchmark_row({"a": {"mean": 0.0, "sd": 1.0}})]  # b missing
    with pytest.raises(ValueError, match="missing.*'b'"):
        list(
            z_score_sum_against_benchmark(
                inputs,
                benchmark_obs=benchmark,
                component_aliases={"a": "a", "b": "b"},
            )
        )


def test_z_score_sum_rejects_zero_sd() -> None:
    inputs = {"a": [_Row(_fid("sp"), 1.0)]}
    benchmark = [_benchmark_row({"a": {"mean": 0.0, "sd": 0.0}})]
    with pytest.raises(ValueError, match="sd.*must be positive"):
        list(
            z_score_sum_against_benchmark(
                inputs,
                benchmark_obs=benchmark,
                component_aliases={"a": "a"},
            )
        )


def test_z_score_sum_rejects_unknown_alias() -> None:
    inputs = {"a": [_Row(_fid("sp"), 1.0)]}
    with pytest.raises(ValueError, match="not present as input"):
        list(
            z_score_sum_against_benchmark(
                inputs,
                benchmark_obs=[_benchmark_row({})],
                component_aliases={"pop_density": "wrong_alias"},
            )
        )


def test_z_score_sum_rejects_empty_component_map() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        list(
            z_score_sum_against_benchmark(
                {},
                benchmark_obs=[_benchmark_row({})],
                component_aliases={},
            )
        )


def test_z_score_sum_rejects_empty_benchmark_obs() -> None:
    inputs = {"pop_density": [_Row(_fid("sp"), 1.0)]}
    with pytest.raises(ValueError, match="no benchmark observations"):
        list(
            z_score_sum_against_benchmark(
                inputs,
                benchmark_obs=[],
                component_aliases={"pop_density": "pop_density"},
            )
        )


def test_z_score_sum_rejects_non_object_value_type() -> None:
    """A row with value_type!='object' (e.g. legacy numeric
    benchmark from before the suffix→composite refactor) must NOT
    be consumed."""
    inputs = {"pop_density": [_Row(_fid("sp"), 1.0)]}
    with pytest.raises(
        ValueError, match="no benchmark observation has value_type='object'"
    ):
        list(
            z_score_sum_against_benchmark(
                inputs,
                benchmark_obs=[_Row(_fid("b"), 0.123, value_type="numeric")],
                component_aliases={"pop_density": "pop_density"},
            )
        )


# ---- grouped_mean (Pattern E) ---------------------------------------


def test_grouped_mean_per_group_average() -> None:
    grouped: dict[Any, list[_Row]] = {
        _fid("g0"): [_Row(_fid("sp0"), 4.0), _Row(_fid("sp1"), 6.0)],
        _fid("g1"): [_Row(_fid("sp2"), 10.0), _Row(_fid("sp3"), 20.0)],
    }
    rows = {r.feature_id: r.value for r in grouped_mean(grouped)}
    assert rows[_fid("g0")] == pytest.approx(5.0)
    assert rows[_fid("g1")] == pytest.approx(15.0)


def test_grouped_mean_skips_none_values() -> None:
    grouped: dict[Any, list[_Row]] = {
        _fid("g0"): [
            _Row(_fid("sp0"), None),
            _Row(_fid("sp1"), 10.0),
        ],
        _fid("g1"): [_Row(_fid("sp2"), None)],  # all None → skipped
    }
    rows = {r.feature_id: r.value for r in grouped_mean(grouped)}
    assert rows[_fid("g0")] == 10.0
    assert _fid("g1") not in rows


# ---- grouped_population_weighted_mean (Pattern F) -------------------

_REGION, _G0, _G1, _G2 = (_fid(name) for name in ("R", "g0", "g1", "g2"))


def _weighted(
    values: dict[Any, float | None],
    people: dict[Any, float | None],
    multipliers: dict[Any, float | None] | None = None,
    *,
    members: dict[Any, list[Any]] | None = None,
    **kwargs: Any,
) -> dict[Any, float]:
    return grouped_population_weighted_mean(
        members or {_REGION: [_G0, _G1, _G2]}, values, people, multipliers, **kwargs
    )


def test_grouped_population_weighted_mean_basic() -> None:
    got = _weighted({_G0: 10.0, _G1: 20.0}, {_G0: 100.0, _G1: 300.0})
    assert got == {_REGION: (10 * 100 + 20 * 300) / 400}


def test_a_member_without_a_value_row_takes_no_part() -> None:
    """``values`` does not name g1, so its 999 people are nobody's business, whatever
    the rule for nulls; nor is g2, which no one knows anything about."""
    for keep in (False, True):
        got = _weighted({_G0: 10.0}, {_G0: 5.0, _G1: 999.0}, keep_null_weights=keep)
        assert got == {_REGION: 10.0}


def test_a_null_counts_in_the_weight_only_when_asked() -> None:
    """Legacy: ``(pop_est * value).sum() / pop_est.sum()``. g1 has people and a null."""
    values = {_G0: 10.0, _G1: None}
    people: dict[Any, float | None] = {_G0: 100.0, _G1: 900.0}
    assert _weighted(values, people) == {_REGION: 10.0}
    assert _weighted(values, people, keep_null_weights=True) == {_REGION: 1.0}
    # Its people are checked only when they count.
    del people[_G1]
    assert _weighted(values, people) == {_REGION: 10.0}
    with pytest.raises(PreconditionFailedError, match="has no population"):
        _weighted(values, people, keep_null_weights=True)


def test_a_valued_square_without_population_raises() -> None:
    """Missing population is not zero population: leaving the square out would take its
    value from the numerator and its people from the denominator, and quietly shrink
    the city. A scenario that means "nobody lives here" sets the population to 0."""
    for people in ({_G0: 5.0}, {_G0: 5.0, _G1: None}):
        with pytest.raises(
            PreconditionFailedError, match="has no population"
        ) as caught:
            _weighted({_G0: 10.0, _G1: 99.0}, people)
        assert repr(_G1) in str(caught.value)


def test_a_group_of_no_people_or_no_values_has_no_mean() -> None:
    assert _weighted({_G0: 10.0}, {_G0: 0.0}) == {}
    for keep in (False, True):
        assert _weighted({_G0: None}, {_G0: 5.0}, keep_null_weights=keep) == {}


def test_each_group_averages_its_own_members() -> None:
    other = _fid("S")
    got = _weighted(
        {_G0: 1.0, _G1: 2.0, _G2: 3.0},
        {_G0: 1.0, _G1: 1.0, _G2: 2.0},
        members={_REGION: [_G0, _G1], other: [_G1, _G2]},
    )
    assert got == {_REGION: 1.5, other: 8 / 3}


def test_the_mean_does_not_depend_on_the_order_of_the_squares() -> None:
    """Both sums are exact before they are rounded, so the bits are the same too."""
    rng = random.Random(7)
    squares = [_fid(f"s{i}") for i in range(2_000)]
    values = {s: rng.uniform(-1e3, 1e3) for s in squares}
    people = {s: 10 ** rng.uniform(-6, 6) for s in squares}
    shares = {s: rng.random() for s in squares}

    def mean(order: list[Any]) -> float:
        return _weighted(values, people, shares, members={_REGION: order})[_REGION]

    first = mean(squares)
    for _ in range(5):
        rng.shuffle(squares)
        assert mean(squares) == first


# ---- coverage multiplier: the boundary weighting ---------------------


def test_grouped_pop_weighted_applies_coverage_multiplier() -> None:
    """Σ(v·w·m) / Σ(w·m): a boundary cell brings only the people inside the region.

    g0 is fully inside (m=1.0) with 100 people scoring 10; g1 is 25 % inside (m=0.25)
    with 100 people scoring 20. Effective weights are 100 and 25, so the mean pulls
    toward g0: (10·100 + 20·25) / 125 = 12.0. Under the old all-or-nothing rule g1
    would have counted at its FULL 100 people (mean 15.0) or not at all (mean 10.0)."""
    values, people = {_G0: 10.0, _G1: 20.0}, {_G0: 100.0, _G1: 100.0}
    assert _weighted(values, people, {_G0: 1.0, _G1: 0.25}) == {_REGION: 12.0}
    assert _weighted(values, people) == {_REGION: 15.0}


def test_grouped_pop_weighted_raises_on_missing_multiplier() -> None:
    """A *declared* multiplier that resolves to None is a missing attribute, not an
    implicit 1.0 — silently treating it as full coverage would over-count exactly the
    boundary cells the mechanism exists to apportion."""
    for shares in ({}, {_G0: None}):
        with pytest.raises(PreconditionFailedError, match="no usable 'share'"):
            _weighted(
                {_G0: 10.0}, {_G0: 100.0}, shares, multiplier_attribute_key="share"
            )


@pytest.mark.parametrize("bad", [-0.1, 1.5, float("nan"), float("inf")])
def test_grouped_pop_weighted_rejects_out_of_range_multiplier(bad: float) -> None:
    with pytest.raises(PreconditionFailedError):
        _weighted({_G0: 10.0}, {_G0: 100.0}, {_G0: bad})


# ---- numeric corruption guards (NaN / Inf / negative weight) -------


def test_grouped_mean_skips_nan_and_inf_values() -> None:
    grouped: dict[Any, list[_Row]] = {
        _fid("g0"): [
            _Row(_fid("sp0"), float("nan")),
            _Row(_fid("sp1"), float("inf")),
            _Row(_fid("sp2"), 8.0),
        ],
    }
    rows = list(grouped_mean(grouped))
    assert rows[0].value == pytest.approx(8.0)


def test_element_wise_max_drops_features_with_nan_in_any_input() -> None:
    inputs = {
        "a": [_Row(_fid("sp1"), float("nan")), _Row(_fid("sp2"), 0.5)],
        "b": [_Row(_fid("sp1"), 0.7), _Row(_fid("sp2"), 0.3)],
    }
    rows = {r.feature_id: r.value for r in _rows(element_wise_max(inputs))}
    # sp1 dropped (nan in 'a'); sp2 keeps max(0.5, 0.3)=0.5
    assert _fid("sp1") not in rows
    assert rows[_fid("sp2")] == 0.5


@pytest.mark.parametrize(
    ("bad", "says"),
    [
        (-1.0, "negative population weight"),
        (float("inf"), "non-finite"),
        (float("nan"), "non-finite"),
    ],
)
def test_grouped_pop_weighted_rejects_bad_weight(bad: float, says: str) -> None:
    with pytest.raises(PreconditionFailedError, match=says):
        _weighted({_G0: 10.0}, {_G0: bad})


def test_grouped_pop_weighted_reads_a_nonfinite_value_as_a_null() -> None:
    values, people = {_G0: float("nan"), _G1: 20.0}, {_G0: 300.0, _G1: 100.0}
    assert _weighted(values, people) == {_REGION: 20.0}
    assert _weighted(values, people, keep_null_weights=True) == {_REGION: 5.0}


# ---- _params: AccessScoreParams -------------------------------------


def test_access_score_params_defaults() -> None:
    p = AccessScoreParams()
    assert p.threshold_m == 500
    assert p.slope == 5.0


def test_access_score_params_rejects_zero_threshold() -> None:
    with pytest.raises(ValueError, match="threshold_m"):
        AccessScoreParams(threshold_m=0)


def test_access_score_params_rejects_zero_slope() -> None:
    with pytest.raises(ValueError, match="slope"):
        AccessScoreParams(slope=0.0)


def test_access_score_params_rejects_extra_field() -> None:
    with pytest.raises(ValueError):
        AccessScoreParams(threshold_m=500, slope=5.0, mystery=1.0)


# ---- _params: DailyLivingParams -------------------------------------


def test_daily_living_params_default_equal_weights() -> None:
    p = DailyLivingParams()
    assert sum(p.weights.values()) == pytest.approx(1.0)
    assert all(w == 0.25 for w in p.weights.values())


def test_daily_living_params_rejects_negative_weight() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        DailyLivingParams(weights={"a": -0.1, "b": 0.5})


def test_daily_living_params_rejects_inf_weight() -> None:
    with pytest.raises(ValueError, match="finite"):
        DailyLivingParams(weights={"a": float("inf"), "b": 0.5})


def test_daily_living_params_rejects_nan_weight() -> None:
    with pytest.raises(ValueError, match="finite"):
        DailyLivingParams(weights={"a": float("nan"), "b": 0.5})


def test_element_wise_weighted_mean_rejects_inf_weight() -> None:
    inputs = {"a": [], "b": []}
    with pytest.raises(ValueError, match="finite"):
        list(element_wise_weighted_mean(inputs, weights={"a": float("inf"), "b": 0.5}))


def test_access_score_params_rejects_inf_slope() -> None:
    with pytest.raises(ValueError, match="finite"):
        AccessScoreParams(slope=float("inf"))


def test_daily_living_params_rejects_empty_weights() -> None:
    with pytest.raises(ValueError, match="empty"):
        DailyLivingParams(weights={})


def test_daily_living_params_rejects_zero_total() -> None:
    with pytest.raises(ValueError, match="positive"):
        DailyLivingParams(weights={"a": 0.0, "b": 0.0})


# ---- _params: WalkabilityParams -------------------------------------


def test_walkability_params_default_aliases() -> None:
    p = WalkabilityParams()
    assert p.component_aliases == {
        "pop_density": "pop_density",
        "intersection_density": "intersection_density",
        "daily_living": "daily_living",
    }


def test_walkability_params_rejects_empty_aliases() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        WalkabilityParams(component_aliases={})


def test_walkability_params_rejects_duplicate_aliases() -> None:
    """Two components mapped to the same input alias would silently
    use the same rows for both terms in the z-sum — explicit reject."""
    with pytest.raises(ValueError, match="unique"):
        WalkabilityParams(
            component_aliases={"pop_density": "shared", "daily_living": "shared"}
        )


def test_walkability_params_rejects_empty_component_name() -> None:
    with pytest.raises(ValueError, match="component name"):
        WalkabilityParams(component_aliases={"   ": "alias"})


def test_walkability_params_rejects_empty_alias() -> None:
    with pytest.raises(ValueError, match="input alias.*non-empty"):
        WalkabilityParams(component_aliases={"comp": "   "})
