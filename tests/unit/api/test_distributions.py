from __future__ import annotations

import math

import pytest

from ghsci.api.distributions import percentile_sample


def test_percentile_sample_is_fixed_bounded_and_r7_interpolated() -> None:
    sample = percentile_sample([0.0, 10.0], stops=5)
    assert sample == [0.0, 2.5, 5.0, 7.5, 10.0]


def test_percentile_sample_drops_non_finite_values() -> None:
    sample = percentile_sample([math.nan, 4.0, math.inf], stops=3)
    assert sample == [4.0, 4.0, 4.0]


def test_percentile_sample_rejects_an_invalid_resolution() -> None:
    with pytest.raises(ValueError, match="at least two"):
        percentile_sample([1.0], stops=1)
