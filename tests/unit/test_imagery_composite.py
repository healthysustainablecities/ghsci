"""The streaming composite behind the green-space NDVI (ADR 0019)."""

from __future__ import annotations

import numpy as np
import pytest

from ghsci.imagery.composite import (
    SCL_EXCLUDED,
    MeanComposite,
    clear_pixels,
    normalised_difference,
)

pytestmark = pytest.mark.unit


def test_clear_pixels_masks_cloud_shadow_and_no_data_only() -> None:
    scl = np.arange(12, dtype=np.uint8).reshape(3, 4)
    clear = clear_pixels(scl)
    assert {int(c) for c in scl[~clear]} == set(SCL_EXCLUDED)
    # vegetation (4), bare soil (5), water (6), unclassified (7) and snow (11) stay
    assert {int(c) for c in scl[clear]} == {2, 4, 5, 6, 7, 11}


def test_normalised_difference_is_nan_where_undefined() -> None:
    nir = np.array([0.4, 0.0, 0.3, 0.05])
    red = np.array([0.1, 0.0, -0.2, 0.05])
    v = normalised_difference(nir, red)
    assert v[0] == pytest.approx(0.6)
    assert np.isnan(v[1])  # 0 / 0
    assert np.isnan(v[2])  # 0.5 / 0.1 = 5: a negative reflectance, not an observation
    assert v[3] == 0.0


def test_mean_composite_averages_only_usable_observations() -> None:
    comp = MeanComposite((1, 3))
    comp.add(np.array([[0.2, 0.4, np.nan]]), np.array([[True, False, True]]))
    comp.add(np.array([[0.6, 0.8, 0.5]]), np.array([[True, True, False]]))
    cloudy = np.zeros((1, 3), bool)  # a fully cloudy scene adds nothing
    comp.add(np.array([[0.9, 0.9, 0.9]]), cloudy)
    np.testing.assert_allclose(comp.mean(), [[0.4, 0.8, np.nan]], rtol=1e-6)
    np.testing.assert_array_equal(comp.count, [[2, 1, 0]])
    assert comp.scenes_used == 2
    assert comp.mean().dtype == np.float32
