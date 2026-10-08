"""Aligned block allocation contract (ADR 0002 §9.1).

The assertions that matter scientifically: population is conserved over a complete
partition; an extent shortfall RAISES rather than silently under-counting; NoData is
resolved by policy and never confused with extent; and ``zero`` preserves the valid part
of a partially-NoData cell instead of deleting it.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import rasterio
from rasterio.windows import Window

from ghsci.loaders.builtins._grid_allocation import allocate_block
from ghsci.loaders.builtins._grid_registry import G1_MOLLWEIDE_100M, GridDefinition
from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams
from ghsci.storage.ids import FeatureTypeId

GHS_POP = (
    Path(__file__).resolve().parents[2]
    / "src/ghsci/loaders/data/las_palmas_ghs_pop_e2020_r2022a.tif"
)

pytestmark = pytest.mark.unit


def _params(nodata_policy: str = "error") -> RasterGridLoaderParams:
    return RasterGridLoaderParams.model_validate(
        {
            "source_path": "unused.tif",
            "feature_type_id": str(FeatureTypeId(uuid4())),
            "attribute_key": "population_total",
            "unit": "people",
            "nodata_policy": nodata_policy,
        }
    )


def _alloc(block, *, policy="error", overlap=1.0, shape=None, nodata=-200.0):
    block = np.asarray(block, dtype="float64")
    return allocate_block(
        block,
        params=_params(policy),
        nodata=nodata,
        expected_shape=shape or (block.shape[0], block.shape[1]),
        analysis_overlap=overlap,
        record_ref="g_test_0_0",
    )


# ---- the happy path ---------------------------------------------------


def test_fully_valid_block_sums_exactly() -> None:
    got = _alloc([[1.0, 2.0], [3.0, 4.5]])
    assert got.value == 10.5
    assert got.valid_pixels == 4
    assert got.nodata_pixels == got.outside_pixels == 0


def test_conserves_population_over_a_complete_partition_of_real_ghs_pop() -> None:
    """Σ(allocated cells) == Σ(source valid pixels), to the ADR's aligned tolerance."""
    with rasterio.open(GHS_POP) as src:
        data = src.read(1, window=Window(5000, 5000, 1000, 1000), masked=False)
        nodata = src.nodata
    values = np.asarray(data, dtype="float64")
    source_total = math.fsum(values[(values != nodata) & np.isfinite(values)].ravel())

    k = 10  # a 1 km lattice over 100 m pixels -> 10x10 blocks
    allocated = []
    for i in range(0, 1000, k):
        for j in range(0, 1000, k):
            got = allocate_block(
                values[i : i + k, j : j + k],
                params=_params("zero"),
                nodata=nodata,
                expected_shape=(k, k),
                analysis_overlap=1.0,
                record_ref=f"g_test_{i}_{j}",
            )
            if got.value is not None:
                allocated.append(got.value)
    total = math.fsum(allocated)
    assert abs(total - source_total) <= 1e-6 + 1e-12 * abs(source_total)


# ---- extent shortfall is NOT NoData -----------------------------------


def test_partial_edge_block_inside_analysis_region_raises_as_extent_failure() -> None:
    with pytest.raises(ValueError, match="beyond the source raster's extent"):
        _alloc([[1.0, 2.0]], shape=(2, 2), overlap=0.5)


def test_partial_edge_block_outside_analysis_region_does_not_raise() -> None:
    """A buffer cell hanging off the raster is not a provisioning failure. It is
    unknown, though: half the cell was never modelled, so the covered half's sum is
    not the cell's value (it used to be stored as one, flagged ok, and painted low).
    The covered sum is still reported as ``valid_value`` so conservation holds."""
    got = _alloc([[1.0, 2.0]], shape=(2, 2), overlap=0.0)
    assert got.value is None
    assert got.valid_value == 3.0
    assert got.outside_pixels == 2


def test_partial_edge_block_with_nodata_outside_analysis_region_is_unknown() -> None:
    got = _alloc([[1.0, -200.0]], shape=(2, 2), overlap=0.0, policy="zero")
    assert got.value is None
    assert got.valid_value == 1.0


def test_off_frame_buffer_cell_hanging_off_the_raster_is_unknown_too() -> None:
    """The coverage-fraction twin of the rule above."""
    from shapely.geometry import box

    from ghsci.loaders.builtins._grid_allocation import _resolve_off_frame_cell

    def resolve(overlap: float) -> Any:
        return _resolve_off_frame_cell(
            value=3.0,
            valid_area=2.0,
            cell_raster=box(0, 0, 2, 2),
            raster_extent=box(0, 0, 2, 1),  # the raster ends halfway through the cell
            pixel_area=1.0,
            analysis_overlap=overlap,
            record_ref="g_test_0_0",
            params=_params("zero"),
        )

    got = resolve(0.0)
    assert got.value is None
    assert got.valid_value == 3.0
    with pytest.raises(ValueError, match="beyond the source raster's extent"):
        resolve(0.5)


def test_wholly_uncovered_buffer_cell_is_unknown_not_dropped() -> None:
    """Emitted with an unknown value, not skipped: lattice membership is a property of
    the grid and the region, never of the raster's footprint or its NoData mask."""
    got = _alloc(np.empty((0, 0)), shape=(2, 2), overlap=0.0)
    assert got.value is None
    assert got.outside_pixels == 4


def test_extent_failure_message_names_the_coverage() -> None:
    with pytest.raises(ValueError, match=r"2/4 source pixels covered"):
        _alloc([[1.0, 2.0]], shape=(2, 2), overlap=1.0)


# ---- NoData resolved by policy ----------------------------------------


def test_zero_policy_preserves_the_valid_part_never_deletes_it() -> None:
    """The failure this rule exists to prevent: a 90%-populated cell with a hole must
    not be scored 0."""
    got = _alloc([[10.0, 20.0], [30.0, -200.0]], policy="zero")
    assert got.value == 60.0  # NOT 0.0
    assert got.valid_pixels == 3 and got.nodata_pixels == 1


def test_missing_policy_yields_unknown_not_zero() -> None:
    got = _alloc([[10.0, -200.0]], policy="missing")
    assert got.value is None
    assert got.valid_pixels == 1 and got.nodata_pixels == 1


def test_error_policy_raises_for_an_analysis_cell() -> None:
    with pytest.raises(ValueError, match="no data for 1 of 2 pixels"):
        _alloc([[10.0, -200.0]], policy="error")


def test_all_nodata_analysis_cell_follows_policy() -> None:
    assert _alloc([[-200.0, -200.0]], policy="zero").value == 0.0
    assert _alloc([[-200.0, -200.0]], policy="missing").value is None
    with pytest.raises(ValueError, match="no data anywhere"):
        _alloc([[-200.0, -200.0]], policy="error")


@pytest.mark.parametrize(
    ("policy", "expected_value", "wants_diagnostic"),
    [("zero", 0.0, False), ("missing", None, False), ("error", None, True)],
)
def test_all_nodata_buffer_cell_follows_the_policy_like_an_analysis_cell(
    policy: str, expected_value: float | None, wants_diagnostic: bool
) -> None:
    """NoData is decided once. A buffer cell the raster covers but holds no valid pixel
    for is what the policy says NoData is: WorldPop's constrained rasters spell
    unsettled land NoData, and calling those cells "unknown" dropped them from every
    neighbourhood density near the boundary (and, through the shared node-to-cell map,
    from intersection density too). It is still emitted either way, and a strict
    policy still never fails the run over a buffer cell."""
    got = _alloc([[-200.0, -200.0]], policy=policy, overlap=0.0)
    assert got.value == expected_value
    assert got.nodata_pixels == 2
    assert (got.diagnostic is not None) is wants_diagnostic


def test_all_nodata_buffer_cell_hanging_off_the_raster_stays_unknown() -> None:
    """Part of it was never modelled, so zero would be a claim the data cannot make."""
    got = _alloc([[-200.0, -200.0]], policy="zero", overlap=0.0, shape=(2, 2))
    assert got.value is None
    assert got.outside_pixels == 2


def test_off_frame_all_nodata_buffer_cell_follows_the_policy_too() -> None:
    """The coverage-fraction twin: same rule, same answers."""
    from shapely.geometry import box

    from ghsci.loaders.builtins._grid_allocation import _resolve_off_frame_cell

    def resolve(policy: str, raster_extent: Any) -> Any:
        return _resolve_off_frame_cell(
            value=float("nan"),
            valid_area=0.0,
            cell_raster=box(0, 0, 2, 2),
            raster_extent=raster_extent,
            pixel_area=1.0,
            analysis_overlap=0.0,
            record_ref="g_test_0_0",
            params=_params(policy),
        )

    covered = box(-1, -1, 3, 3)
    assert resolve("zero", covered).value == 0.0
    assert resolve("missing", covered).value is None
    strict = resolve("error", covered)
    assert strict.value is None and strict.diagnostic is not None
    assert resolve("zero", box(0, 0, 2, 1)).value is None  # hangs off the raster


def test_nan_counts_as_nodata_even_without_a_sentinel() -> None:
    got = _alloc([[1.0, float("nan")]], policy="zero", nodata=None)
    assert got.value == 1.0 and got.nodata_pixels == 1


# ---- buffer-only partial NoData: the ADR 0002 table -------------------


@pytest.mark.parametrize(
    ("policy", "expected_value", "wants_diagnostic"),
    [("zero", 10.0, False), ("missing", None, False), ("error", None, True)],
)
def test_buffer_only_partial_nodata_follows_the_adr_table(
    policy: str, expected_value: float | None, wants_diagnostic: bool
) -> None:
    """A strict policy must NOT fail the run over a buffer-only cell — it records
    unknown plus a diagnostic."""
    got = _alloc([[10.0, -200.0]], policy=policy, overlap=0.0)
    assert got.value == expected_value
    assert (got.diagnostic is not None) is wants_diagnostic


# ---- integration with the congruence gate -----------------------------


def test_expected_shape_comes_from_the_congruence_block_size() -> None:
    """The k×k the allocator expects is exactly what congruence measured."""
    with rasterio.open(GHS_POP) as src:
        result = GridDefinition(crs="ESRI:54009", cell_size_m=500.0).congruence(
            src.crs, src.transform
        )
        assert result.ok
        assert (result.block_rows, result.block_cols) == (5, 5)
        data = src.read(1, window=Window(5000, 5000, 5, 5), masked=False)
        nodata = src.nodata
    got = allocate_block(
        np.asarray(data, dtype="float64"),
        params=_params("zero"),
        nodata=nodata,
        expected_shape=(result.block_rows, result.block_cols),
        analysis_overlap=1.0,
        record_ref=G1_MOLLWEIDE_100M.record_ref(0, 0),
    )
    assert got.valid_pixels + got.nodata_pixels + got.outside_pixels == 25
    assert got.value is not None and got.value >= 0.0
