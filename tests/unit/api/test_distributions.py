from __future__ import annotations

import math

import pytest

from ghsci.api.distributions import class_totals, percentile_sample


def test_percentile_sample_is_fixed_bounded_and_r7_interpolated() -> None:
    sample = percentile_sample([0.0, 10.0], stops=5)
    assert sample == [0.0, 2.5, 5.0, 7.5, 10.0]


def test_percentile_sample_drops_non_finite_values() -> None:
    sample = percentile_sample([math.nan, 4.0, math.inf], stops=3)
    assert sample == [4.0, 4.0, 4.0]


def test_percentile_sample_rejects_an_invalid_resolution() -> None:
    with pytest.raises(ValueError, match="at least two"):
        percentile_sample([1.0], stops=1)


def test_class_totals_count_as_a_step_paints_and_sum_the_weights() -> None:
    # 20 is at a break, so it is in the class above it, as the map colours it.
    values = {"a": 5.0, "b": 20.0, "c": 25.0, "d": 99.0}
    weights = {"a": 1.0, "b": 2.0, "c": None, "d": math.nan}
    assert class_totals(values, [20.0, 50.0], weights) == ([1, 2, 1], [1.0, 2.0, 0.0])
    assert class_totals(values, [20.0, 50.0]) == ([1, 2, 1], None)
    assert class_totals(values, []) == ([4], None)
    assert class_totals({}, [1.0], {}) == ([0, 0], [0.0, 0.0])
