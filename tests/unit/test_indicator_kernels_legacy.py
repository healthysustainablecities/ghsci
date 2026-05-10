"""Tier 2 unit tests for the legacy kernel helpers (M10.6).

Per ``docs/architecture/M10_LEGACY_PARITY_PLAN.md`` §3: the
legacy kernels (``binary_access_score``, ``sum_components``,
``within_city_z_sum``) reproduce the formulas used in the
published GHSCI 25-city study (Liu et al. 2022). Test against
hand-computed expected values; verify edge cases match legacy
behavior.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest

from ghsci.indicators.builtins._kernels import (
    binary_access_score,
    sum_components,
    within_city_z_sum,
)


@dataclass
class _Row:
    feature_id: Any
    value_numeric: float | None
    attribute_key: str = ""
    value_json: Any | None = None
    value_type: str = "numeric"


def _fid(label: str) -> UUID:
    return UUID(int=hash(label) & ((1 << 128) - 1))


# ---- binary_access_score ------------------------------------------


def test_binary_at_zero_distance_is_one() -> None:
    assert binary_access_score(0.0, threshold_m=500) == 1.0


def test_binary_just_below_threshold_is_one() -> None:
    assert binary_access_score(499.99, threshold_m=500) == 1.0


def test_binary_at_threshold_exactly_is_one() -> None:
    """Legacy uses ``d ≤ threshold_m`` (≤, not <). At d=T, score=1."""
    assert binary_access_score(500.0, threshold_m=500) == 1.0


def test_binary_just_above_threshold_is_zero() -> None:
    assert binary_access_score(500.01, threshold_m=500) == 0.0


def test_binary_far_above_threshold_is_zero() -> None:
    assert binary_access_score(10000.0, threshold_m=500) == 0.0


def test_binary_none_distance_is_zero() -> None:
    assert binary_access_score(None, threshold_m=500) == 0.0


def test_binary_nan_inf_negative_distance_is_zero() -> None:
    """Same fail-closed posture as soft_threshold_score."""
    assert binary_access_score(math.nan, threshold_m=500) == 0.0
    assert binary_access_score(float("inf"), threshold_m=500) == 0.0
    assert binary_access_score(float("-inf"), threshold_m=500) == 0.0
    assert binary_access_score(-100.0, threshold_m=500) == 0.0


def test_binary_alternative_threshold() -> None:
    assert binary_access_score(800.0, threshold_m=1000) == 1.0
    assert binary_access_score(1001.0, threshold_m=1000) == 0.0


# ---- sum_components -----------------------------------------------


def test_sum_components_three_aliases() -> None:
    """Legacy daily-living: sum of 3 binary scores per feature."""
    inputs = {
        "fresh_food_market": [_Row(_fid("sp1"), 1.0), _Row(_fid("sp2"), 0.0)],
        "convenience": [_Row(_fid("sp1"), 0.0), _Row(_fid("sp2"), 1.0)],
        "pt_any": [_Row(_fid("sp1"), 1.0), _Row(_fid("sp2"), 1.0)],
    }
    rows = {r.feature_id: r.value for r in sum_components(inputs)}
    assert rows[_fid("sp1")] == pytest.approx(2.0)  # 1 + 0 + 1
    assert rows[_fid("sp2")] == pytest.approx(2.0)  # 0 + 1 + 1


def test_sum_components_drops_features_missing_an_alias() -> None:
    """If a feature is absent from any alias the composite cannot
    report a sum (would silently under-count). Drop the row."""
    inputs = {
        "a": [_Row(_fid("sp1"), 1.0)],
        "b": [_Row(_fid("sp1"), 1.0), _Row(_fid("sp2"), 1.0)],  # sp2 missing in 'a'
    }
    rows = list(sum_components(inputs))
    assert len(rows) == 1
    assert rows[0].feature_id == _fid("sp1")
    assert rows[0].value == pytest.approx(2.0)


def test_sum_components_skips_non_finite_values() -> None:
    """Non-finite upstream values are filtered by _index_by_feature
    before sum_components sees them; that drops the feature from
    the composite (same alignment rule as element_wise_max)."""
    inputs = {
        "a": [_Row(_fid("sp1"), float("nan")), _Row(_fid("sp2"), 1.0)],
        "b": [_Row(_fid("sp1"), 1.0), _Row(_fid("sp2"), 1.0)],
    }
    rows = list(sum_components(inputs))
    # sp1 dropped (nan in 'a'); sp2 keeps sum=2.0
    assert len(rows) == 1
    assert rows[0].feature_id == _fid("sp2")
    assert rows[0].value == pytest.approx(2.0)


# ---- within_city_z_sum ---------------------------------------------


def test_within_city_z_sum_constant_component_yields_zero() -> None:
    """sd=0 → component's z-score is NaN per pandas. With only that
    one component the row sum is 0.0 (pandas .sum(axis=1) default
    min_count=0 of all-NaN). Reproduces legacy behavior — does NOT
    raise."""
    inputs = {
        "a": [_Row(_fid("sp1"), 5.0), _Row(_fid("sp2"), 5.0)],
    }
    rows = list(within_city_z_sum(inputs, component_aliases={"a": "a"}))
    assert len(rows) == 2
    for r in rows:
        assert r.value == 0.0


def test_within_city_z_sum_single_value_yields_zero() -> None:
    """Need ≥ 2 finite values to compute sample sd. With < 2,
    pandas-mirrored behavior treats the column as all-NaN and the
    row sum becomes 0.0 — does NOT raise."""
    inputs = {"a": [_Row(_fid("sp1"), 5.0)]}
    rows = list(within_city_z_sum(inputs, component_aliases={"a": "a"}))
    assert len(rows) == 1
    assert rows[0].value == 0.0


def test_within_city_z_sum_one_constant_one_normal() -> None:
    """Two components: one constant (NaN z-scores), one with
    variation. Per pandas, each row's sum = 0 + finite_z."""
    inputs = {
        "constant": [
            _Row(_fid("sp1"), 5.0),
            _Row(_fid("sp2"), 5.0),
            _Row(_fid("sp3"), 5.0),
        ],
        "varying": [
            _Row(_fid("sp1"), 1.0),
            _Row(_fid("sp2"), 2.0),
            _Row(_fid("sp3"), 3.0),
        ],
    }
    rows = {
        r.feature_id: r.value
        for r in within_city_z_sum(
            inputs, component_aliases={"constant": "constant", "varying": "varying"}
        )
    }
    # constant column → NaN z-score for every row → skipped in sum
    # varying column: mean=2, sd=1, z = [-1, 0, 1]
    assert rows[_fid("sp1")] == pytest.approx(-1.0, rel=1e-9)
    assert rows[_fid("sp2")] == pytest.approx(0.0, abs=1e-9)
    assert rows[_fid("sp3")] == pytest.approx(1.0, rel=1e-9)


def test_within_city_z_sum_feature_missing_one_component() -> None:
    """A feature missing one component: pandas .sum(axis=1) skips
    the NaN cell and sums the remaining z-scores. Does NOT drop
    the feature."""
    inputs = {
        "a": [
            _Row(_fid("sp1"), 1.0),
            _Row(_fid("sp2"), 2.0),
            _Row(_fid("sp3"), 3.0),
        ],
        "b": [
            _Row(_fid("sp1"), 10.0),
            # sp2 missing in 'b'
            _Row(_fid("sp3"), 30.0),
        ],
    }
    rows = {
        r.feature_id: r.value
        for r in within_city_z_sum(inputs, component_aliases={"a": "a", "b": "b"})
    }
    assert _fid("sp2") in rows  # NOT dropped
    # sp2's z(a)=0, z(b)=NaN→skipped → sum=0
    assert rows[_fid("sp2")] == pytest.approx(0.0, abs=1e-9)
    # sp1 + sp3 still finite-z in both → sum of two z-scores
    # a: [1,2,3] → mean=2, sd=1 → z(sp1)=-1, z(sp3)=+1
    # b: [10,30] → mean=20, sd=sqrt(((10-20)^2+(30-20)^2)/(2-1))=sqrt(200)≈14.14
    # z_b(sp1) = (10-20)/14.14 ≈ -0.7071; z_b(sp3) = +0.7071
    expected_sp1 = -1.0 + (10.0 - 20.0) / math.sqrt(200.0)
    expected_sp3 = 1.0 + (30.0 - 20.0) / math.sqrt(200.0)
    assert rows[_fid("sp1")] == pytest.approx(expected_sp1, rel=1e-9)
    assert rows[_fid("sp3")] == pytest.approx(expected_sp3, rel=1e-9)


def test_within_city_z_sum_basic() -> None:
    """Three SPs, one component, hand-computed.

    values = [1, 2, 3]; mean=2, sample sd = sqrt(((1-2)^2 + 0 + (3-2)^2)/2) = 1
    z-scores = [-1, 0, 1]; sum across single component = same.
    """
    inputs = {
        "x": [
            _Row(_fid("sp1"), 1.0),
            _Row(_fid("sp2"), 2.0),
            _Row(_fid("sp3"), 3.0),
        ],
    }
    rows = {
        r.feature_id: r.value
        for r in within_city_z_sum(
            inputs,
            component_aliases={"x": "x"},
        )
    }
    assert rows[_fid("sp1")] == pytest.approx(-1.0, rel=1e-9)
    assert rows[_fid("sp2")] == pytest.approx(0.0, abs=1e-9)
    assert rows[_fid("sp3")] == pytest.approx(1.0, rel=1e-9)


def test_within_city_z_sum_three_components() -> None:
    """Three components sum z-scores — mirror legacy walkability.

    For each component, values [1, 2, 3] → z-scores [-1, 0, 1].
    Per SP, the sum across 3 components is 3× the per-component z.
    """
    inputs = {
        "pop_density": [
            _Row(_fid("sp1"), 1.0),
            _Row(_fid("sp2"), 2.0),
            _Row(_fid("sp3"), 3.0),
        ],
        "intersection_density": [
            _Row(_fid("sp1"), 10.0),
            _Row(_fid("sp2"), 20.0),
            _Row(_fid("sp3"), 30.0),
        ],
        "daily_living": [
            _Row(_fid("sp1"), 0.1),
            _Row(_fid("sp2"), 0.2),
            _Row(_fid("sp3"), 0.3),
        ],
    }
    component_aliases = {
        "pop_density": "pop_density",
        "intersection_density": "intersection_density",
        "daily_living": "daily_living",
    }
    rows = {
        r.feature_id: r.value
        for r in within_city_z_sum(
            inputs,
            component_aliases=component_aliases,
        )
    }
    # sp1: z = -1 per component × 3 components = -3
    # sp2: z = 0 per component × 3 components = 0
    # sp3: z = +1 per component × 3 components = +3
    assert rows[_fid("sp1")] == pytest.approx(-3.0, rel=1e-9)
    assert rows[_fid("sp2")] == pytest.approx(0.0, abs=1e-9)
    assert rows[_fid("sp3")] == pytest.approx(3.0, rel=1e-9)


def test_within_city_z_sum_rejects_unknown_alias() -> None:
    inputs = {"a": [_Row(_fid("sp"), 1.0)]}
    with pytest.raises(ValueError, match="not present as input"):
        list(
            within_city_z_sum(
                inputs,
                component_aliases={"pop_density": "wrong_alias"},
            )
        )


def test_within_city_z_sum_rejects_empty_components() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        list(within_city_z_sum({}, component_aliases={}))


def test_within_city_z_sum_inf_in_column_yields_nan_z_per_pandas() -> None:
    """Codex M10.6.1 round-3 finding: pandas mean(Inf) = Inf,
    std(Inf) = NaN. So a component column containing any Inf
    produces NaN z-scores for every feature — contributing 0 to
    the row sum (skipna=True). v2 must NOT silently filter Inf
    out and compute stats from the remaining finite values; that
    would invent a plausible nonzero z-score from corrupted data.

    Validated against pandas:

        >>> pd.Series([1.0, 2.0, np.inf]).mean()  # = inf
        >>> pd.Series([1.0, 2.0, np.inf]).std()   # = NaN
        >>> # → z-scores all NaN → row sum (skipna) skips them
    """
    inputs = {
        "a": [
            _Row(_fid("sp1"), 1.0),
            _Row(_fid("sp2"), 2.0),
            _Row(_fid("sp3"), float("inf")),  # poisons std → NaN
        ],
    }
    rows = list(within_city_z_sum(inputs, component_aliases={"a": "a"}))
    assert len(rows) == 3
    # Every row's sum is 0 — the only component yields NaN z-scores
    # which skipna drops, leaving an empty sum (= 0).
    for r in rows:
        assert r.value == 0.0


def test_within_city_z_sum_inf_in_one_column_does_not_contaminate_other() -> None:
    """A second component without Inf should still contribute its
    finite z-scores. Per pandas, the Inf-poisoned column yields NaN
    (skipped); the clean column contributes (x - mean)/sd."""
    inputs = {
        "poisoned": [
            _Row(_fid("sp1"), 1.0),
            _Row(_fid("sp2"), 2.0),
            _Row(_fid("sp3"), float("-inf")),
        ],
        "clean": [
            _Row(_fid("sp1"), 10.0),
            _Row(_fid("sp2"), 20.0),
            _Row(_fid("sp3"), 30.0),
        ],
    }
    rows = {
        r.feature_id: r.value
        for r in within_city_z_sum(
            inputs, component_aliases={"poisoned": "poisoned", "clean": "clean"}
        )
    }
    # poisoned column → all-NaN, skipped
    # clean column: mean=20, sd=10, z = [-1, 0, 1]
    assert rows[_fid("sp1")] == pytest.approx(-1.0, rel=1e-9)
    assert rows[_fid("sp2")] == pytest.approx(0.0, abs=1e-9)
    assert rows[_fid("sp3")] == pytest.approx(1.0, rel=1e-9)


def test_within_city_z_sum_all_three_components_for_walkability_pattern() -> None:
    """End-to-end pattern as it'll run for sp_walkability_index__legacy:
    three components, all with variation, all features present in
    all three. Verify the per-feature z-sum matches the legacy
    pandas formula (already covered in
    test_within_city_z_sum_three_components but kept for symmetry
    with the new test set)."""
    pass  # see test_within_city_z_sum_three_components above
