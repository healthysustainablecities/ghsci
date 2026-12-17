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


@pytest.mark.parametrize(
    "distance_m",
    [
        None,
        math.nan,
        1e9,  # math.exp would overflow without the clamp
        math.inf,
        # Corrupted distances: unguarded, the logistic gives them full access.
        -math.inf,
        -1e9,
        -100.0,
    ],
)
def test_soft_threshold_unreachable_or_corrupted_distance_is_zero(
    distance_m: float | None,
) -> None:
    assert soft_threshold_score(distance_m, threshold_m=500, slope=5.0) == 0.0


def _rows(batch: Any) -> list[Any]:
    """A batch's elements as rows (``feature_id``, ``value``)."""
    return [
        SimpleNamespace(feature_id=fid, value=value)
        for fid, value in zip(batch.feature_ids, batch.values, strict=True)
    ]


# ---- element_wise_weighted_mean (Pattern C-mean) --------------------


@pytest.mark.parametrize(
    ("weights", "message"),
    [
        ({"a": 1.0}, "weights keys"),
        ({"a": 1.0, "b": -0.5}, "non-negative"),
        ({"a": 0.0, "b": 0.0}, "positive"),
        ({"a": math.inf, "b": 0.5}, "finite"),
    ],
)
def test_element_wise_weighted_mean_rejects(
    weights: dict[str, float], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        list(element_wise_weighted_mean({"a": [], "b": []}, weights=weights))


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


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"threshold_m": 0}, "threshold_m"),
        ({"slope": 0.0}, "slope"),
        ({"slope": math.inf}, "finite"),
    ],
)
def test_access_score_params_rejects(values: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        AccessScoreParams(**values)


# ---- _params: DailyLivingParams -------------------------------------


@pytest.mark.parametrize(
    ("weights", "message"),
    [
        ({"a": -0.1, "b": 0.5}, "non-negative"),
        ({"a": math.inf, "b": 0.5}, "finite"),
        ({"a": math.nan, "b": 0.5}, "finite"),
        ({}, "empty"),
        ({"a": 0.0, "b": 0.0}, "positive"),
    ],
)
def test_daily_living_params_rejects(weights: dict[str, float], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        DailyLivingParams(weights=weights)


# ---- _params: WalkabilityParams -------------------------------------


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
