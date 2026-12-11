"""Legacy's heat index arithmetic, rule by rule (``ghsci.imagery.legacy_heat_index``;
the parity study's ``lf_guhvi_x.py``, ADR 0019)."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
from shapely.geometry import box

from ghsci.imagery import legacy_grid
from ghsci.imagery.ee_emulation import Layer, Points
from ghsci.imagery.legacy_heat_index import (
    INPUTS,
    classify,
    covered,
    index,
    input_range,
    masked_mean,
    score,
    weighted_quantile,
)

pytestmark = pytest.mark.unit

CRS = "EPSG:32628"
#: Four whole 1 km cells; the buffer adds a ring of cells that do not touch the region.
REGION = box(458_000, 3_110_000, 460_000, 3_112_000)
BUFFER = REGION.buffer(500)
GRIDS = legacy_grid.grids(REGION, BUFFER, CRS)
CELLS = GRIDS["cells"]
INSIDE = covered(CELLS, REGION) > 0
LAND = np.full(CELLS.x.shape, 100.0)
#: Given ranges, so a flat layer scores: 25 is half way.
RANGES = {i.key: (0.0, 50.0) for i in INPUTS if i.fixed is None}


def _flat(value: float, mask: float = 1.0) -> dict[str, Layer]:
    return {
        name: (np.full(points.x.shape, value), np.full(points.x.shape, mask))
        for name, points in GRIDS.items()
    }


def _without(layer: dict[str, Layer], cell: tuple[int, int]) -> dict[str, Layer]:
    """``layer`` with no value on one cell."""
    values, mask = (a.copy() for a in layer["cells"])
    values[cell], mask[cell] = np.nan, 0.0
    return {**layer, "cells": (values, mask)}


def _first_inside() -> tuple[int, int]:
    row, col = np.argwhere(INSIDE)[0]
    return int(row), int(col)


def _all(**replaced: dict[str, Layer]) -> dict[str, dict[str, Layer]]:
    """Every input flat at 25 (lsa 0.5, ndvi -25 so that each transform is 25 or in
    its range), then ``replaced``."""
    layers = {i.key: _flat(25.0) for i in INPUTS}
    layers["ndvi"] = _flat(-25.0)
    layers["lsa"] = _flat(-24.0)  # 1 - v = 25
    return {**layers, **replaced}


def _index(layers: dict[str, dict[str, Layer]], **kwargs: Any) -> Any:
    return index(layers, GRIDS, REGION, BUFFER, LAND, **{"ranges": RANGES, **kwargs})


def test_a_square_half_in_the_region_is_covered_by_half() -> None:
    points = Points(np.array([[500.0]]), np.array([[500.0]]), CRS, 1000.0)
    assert covered(points, box(0, 0, 500, 1000)) == pytest.approx(0.5)


def test_the_range_counts_only_lattice_pixels_centred_in_the_simplified_region() -> (
    None
):
    layer = (np.array([1.0, 2.0, 3.0, 10.0, 0.0]), np.array([1.0, 1, 1, 1, 0]))
    counted = np.array([True, True, True, False, True])
    assert input_range(layer, counted, lambda v: v) == (1.0, 3.0)


def test_a_reversed_input_ranges_on_its_transform() -> None:
    lsa = next(i for i in INPUTS if i.key == "lsa")
    layer = (np.array([0.1, 0.3]), np.ones(2))
    assert input_range(layer, np.array([True, True]), lsa.transform) == pytest.approx(
        (0.7, 0.9)
    )


def test_values_equal_up_to_rounding_are_one_value() -> None:
    """Las Palmas, 2025: the age files give one vulnerable share for the whole city,
    which reaches the lattice as 23.559980 to 23.559984. Scored on that range, a
    cell's 0 to 100 would be the rounding of a 32-bit band."""
    rounding = np.array([23.559980405901676, 23.559984154954087, 23.559982])
    assert input_range((rounding, np.ones(3)), np.full(3, True), abs) is None
    real = np.array([23.5599, 23.5601])
    assert input_range((real, np.ones(2)), np.full(2, True), abs) == (23.5599, 23.5601)


def test_an_input_with_one_value_has_no_range_and_no_score() -> None:
    assert input_range((np.full(3, 7.0), np.ones(3)), np.full(3, True), abs) is None
    assert input_range((np.full(3, 7.0), np.zeros(3)), np.full(3, True), abs) is None
    found = index(_all(), GRIDS, REGION, BUFFER, LAND)  # the lattice's own ranges
    assert found.ranges["lst"] is None
    assert np.isnan(found.scores["lst"]).all()
    assert np.isnan(found.cells["hei"]).all()
    # the fixed ranges still score, so the index is what the others give
    assert np.isfinite(found.cells["guhvi"][INSIDE]).all()


def test_a_score_is_scaled_by_the_cells_land_share() -> None:
    assert score(np.array([10.0]), 0.0, 10.0, np.array([40.0])) == pytest.approx(40.0)


def test_a_score_is_clamped_to_0_and_100() -> None:
    found = score(np.array([20.0, -5.0]), 0.0, 10.0, np.array([100.0, 100.0]))
    assert found.tolist() == [100.0, 0.0]


def test_a_sub_index_weights_each_input_by_its_mask() -> None:
    mean, mask = masked_mean(
        [(np.array([100.0]), np.array([1.0])), (np.array([0.0]), np.array([0.25]))]
    )
    assert mean == pytest.approx(80.0)
    assert mask.tolist() == [1.0]
    nothing, no_mask = masked_mean([(np.array([np.nan]), np.array([1.0]))])
    assert np.isnan(nothing).all()
    assert no_mask.tolist() == [0.0]


def test_where_nobody_lives_the_age_inputs_score_0_inside_the_buffer() -> None:
    cell = _first_inside()
    deprivation = {"shdi": _flat(25.0), "imr": _flat(25.0)}
    age = _index({"popv": _without(_flat(25.0), cell), **deprivation})
    assert age.cells["hsi"][cell] == 0.0
    assert np.isnan(age.cells["popv"][cell])  # the raw value is still missing
    other = _index({"ndbi": _without(_flat(25.0), cell), **deprivation})
    assert np.isnan(other.cells["hsi"][cell])


def test_the_index_is_the_mean_of_the_sub_indices_a_cell_has() -> None:
    cell = _first_inside()
    found = _index(_all(lst=_without(_flat(50.0), cell)))
    cells = found.cells
    assert np.isnan(cells["hei"][cell])
    assert cells["guhvi"][cell] == pytest.approx(
        (cells["hsi"][cell] + cells["aci"][cell]) / 2
    )
    full = INSIDE.copy()
    full[cell] = False
    assert cells["guhvi"][full] == pytest.approx(
        (cells["hei"][full] + cells["hsi"][full] + cells["aci"][full]) / 3
    )
    assert found.quintiles is not None
    assert len(found.quintiles) == 4
    assert set(cells["guhvi_class"][INSIDE]) <= {1.0, 2.0, 3.0, 4.0, 5.0}


def test_without_deprivation_there_is_no_index() -> None:
    layers = _all()
    del layers["shdi"]
    found = _index(layers)
    for key in ("aci", "guhvi", "guhvi_class"):
        assert np.isnan(found.cells[key]).all()
    assert found.quintiles is None
    assert np.isfinite(found.cells["hsi"][INSIDE]).all()


def test_without_the_dependency_ratio_there_is_no_index() -> None:
    """No WorldPop: legacy always has the ratio, so an adaptive capability of the
    deprivation alone is not legacy's."""
    layers = _all()
    del layers["cdr"]
    found = _index(layers)
    for key in ("aci", "guhvi", "guhvi_class"):
        assert np.isnan(found.cells[key]).all()
    assert np.isfinite(found.cells["hsi"][INSIDE]).all()


def test_the_weighted_quantile_is_earth_engines() -> None:
    assert weighted_quantile(np.array([3.0, 1, 2]), np.array([1.0, 1, 2]), 0.5) == 2
    assert weighted_quantile(np.array([1.0, 2]), np.array([1.0, 3]), 0.25) == 1


def test_a_value_on_a_cut_off_is_in_the_lower_class() -> None:
    values = np.array([20.0, 20.1, 80.0, 80.1, np.nan])
    found = classify(values, (20.0, 40.0, 60.0, 80.0))
    assert found[:4].tolist() == [1.0, 2.0, 4.0, 5.0]
    assert np.isnan(found[4])


def test_a_cell_outside_the_region_has_nothing() -> None:
    found = _index(_all())
    assert (~INSIDE).any()
    for key, values in {**found.cells, **found.scores}.items():
        assert np.isnan(values[~INSIDE]).all(), key


def test_a_given_range_replaces_the_lattices() -> None:
    found = _index(_all(lst=_flat(25.0)), ranges={**RANGES, "lst": (0.0, 100.0)})
    assert found.ranges["lst"] == (0.0, 100.0)
    assert found.scores["lst"][INSIDE] == pytest.approx(25.0)
    assert found.ranges["cdr"] == (0.0, 100.0)  # fixed, whatever is given


def test_a_degenerate_given_range_leaves_the_input_unscored() -> None:
    """Earth Engine found one value: legacy masks the input, the lattice's range must
    not stand in for it."""
    varied = {
        name: (np.linspace(10.0, 40.0, p.x.size).reshape(p.x.shape), np.ones(p.x.shape))
        for name, p in GRIDS.items()
    }
    assert _index(_all(lst=varied), ranges={}).ranges["lst"] is not None
    found = _index(_all(lst=varied), ranges={**RANGES, "lst": None})
    assert found.ranges["lst"] is None
    assert np.isnan(found.scores["lst"]).all()


def test_given_region_shares_replace_the_exact_ones() -> None:
    """``legacy_ee`` passes Earth Engine's own clip masks: a square a quarter in the
    region weighs a quarter against the age input's whole buffer weight."""
    cell, other = _first_inside(), tuple(int(i) for i in np.argwhere(INSIDE)[1])
    shares = covered(CELLS, REGION)
    shares[cell], shares[other] = 0.25, 0.0
    found = _index(
        _all(popv=_without(_flat(25.0), cell)), region_shares={"cells": shares}
    )
    assert found.cells["hsi"][cell] == pytest.approx(5 * 0.25 * 50 / (5 * 0.25 + 1))
    assert np.isnan(found.cells["hsi"][other])


def test_a_clip_keeps_the_smaller_of_the_input_and_region_masks() -> None:
    """Earth Engine's clip: a quarter-valid input on a half-covered square weighs a
    quarter, not an eighth."""
    cell = _first_inside()
    shares = covered(CELLS, REGION)
    shares[cell] = 0.5
    values, mask = (a.copy() for a in _flat(0.0)["cells"])
    mask[cell] = 0.25
    ndbi = {**_flat(0.0), "cells": (values, mask)}
    found = _index(_all(ndbi=ndbi), region_shares={"cells": shares})
    # four inputs at a half, popv at its buffer's 1, ndbi (scoring 0) at a quarter
    assert found.cells["hsi"][cell] == pytest.approx(3 * 50 / (3 + 0.25))
