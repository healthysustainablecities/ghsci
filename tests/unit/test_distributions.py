from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ghsci.distributions import class_totals, percentile_sample


def test_percentile_sample_is_fixed_bounded_and_r7_interpolated() -> None:
    sample = percentile_sample([0.0, 10.0], stops=5)
    assert sample == [0.0, 2.5, 5.0, 7.5, 10.0]


# z-scores stored for real cities, each held by many cells. Weighing a tie's two
# neighbours rounds these a step off, and the browser refuses a sample that falls.
TIED_Z_SCORES = (2.155191256830601, -0.030601092896174884, -0.8134023566678155)


@pytest.mark.parametrize("tied", TIED_Z_SCORES)
def test_percentile_sample_keeps_a_tied_value_exact(tied: float) -> None:
    assert percentile_sample([tied] * 3) == [tied] * 101


@given(
    st.lists(
        st.sampled_from(TIED_Z_SCORES) | st.floats(min_value=-1e7, max_value=1e7),
        min_size=2,
    )
)
def test_percentile_sample_rises_from_the_lowest_to_the_highest(
    values: list[float],
) -> None:
    sample = percentile_sample(values)
    assert sample == sorted(sample)
    assert (sample[0], sample[-1]) == (min(values), max(values))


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


def test_class_totals_compare_the_float32_the_map_paints() -> None:
    """The map's codes are of float32 values, so two that round to one are one value:
    0.3 is painted in the class above a break at 0.30000000000000004."""
    values = dict(enumerate([0.0, 0.3, 0.30000000000000004, 10.0]))
    assert class_totals(values, [0.30000000000000004]) == ([1, 3], None)
