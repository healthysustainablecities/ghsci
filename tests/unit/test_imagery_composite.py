"""The streaming composite behind the green-space NDVI (ADR 0019)."""

from __future__ import annotations

import threading
import time
import tracemalloc
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from ghsci._abort import IndicatorAbortedError, bind_abort_check
from ghsci.imagery import composite
from ghsci.imagery.composite import (
    MeanComposite,
    build_composite,
    clear_pixels,
    normalised_difference,
)
from ghsci.imagery.grid import Grid
from ghsci.imagery.read import read_band, read_onto
from ghsci.imagery.scl import SCL_EXCLUDED
from ghsci.imagery.sentinel2 import index_pass, passes
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


def test_clear_pixels_masks_cloud_shadow_and_no_data_only() -> None:
    scl = np.arange(12, dtype=np.uint8).reshape(3, 4)
    clear = clear_pixels(scl)
    assert {int(c) for c in scl[~clear]} == set(SCL_EXCLUDED)
    # vegetation (4), bare soil (5), water (6), unclassified (7) and snow (11) stay
    assert {int(c) for c in scl[clear]} == {2, 4, 5, 6, 7, 11}


def test_the_mask_of_a_classification_takes_about_a_byte_a_pixel() -> None:
    # a pass masks its tiles together, and at 40 m a grid pixel has four of these
    scl = np.arange(1024 * 1024, dtype=np.uint8).reshape(1024, 1024) % 12
    tracemalloc.start()
    clear_pixels(scl)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 2 * scl.size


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


def _tiled(path: Path, size: int = 32) -> str:
    """A band of ``size`` square 10 m pixels in 16 px blocks, no pixel 0 or alike."""
    pixels = np.arange(1, size * size + 1, dtype=np.uint16).reshape(size, size)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=size,
        height=size,
        count=1,
        dtype="uint16",
        crs=s2.CRS,
        transform=from_origin(s2.WEST, s2.NORTH, 10, 10),
        nodata=0,
        tiled=True,
        blockxsize=16,
        blockysize=16,
    ) as dst:
        dst.write(pixels, 1)
    return str(path)


def test_only_the_blocks_holding_a_wanted_pixel_are_read(tmp_path: Path) -> None:
    href = _tiled(tmp_path / "band.tif")
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 32, 32)
    where = np.zeros(grid.shape, bool)
    where[20, 3] = True  # the block at the bottom left, and no other
    got = read_band(href, grid, where)
    whole = read_onto(href, grid)
    np.testing.assert_array_equal(got[16:, :16], whole[16:, :16])
    assert not got[:16].any() and not got[:, 16:].any()


def test_a_block_read_is_the_warped_read_past_the_edge_of_the_file(
    tmp_path: Path,
) -> None:
    href = _tiled(tmp_path / "band.tif")
    # 5 px west of the file and 3 px north, 40 px wide and tall: past its other edges
    grid = Grid(s2.CRS, s2.WEST - 50, s2.NORTH + 30, 10.0, 40, 40)
    every = np.ones(grid.shape, bool)
    np.testing.assert_array_equal(read_band(href, grid, every), read_onto(href, grid))


def test_a_grid_off_the_files_pixels_is_warped_whatever_is_wanted(
    tmp_path: Path,
) -> None:
    href = _tiled(tmp_path / "band.tif")
    grid = Grid(s2.CRS, s2.WEST + 5, s2.NORTH - 5, 10.0, 20, 20)
    none = np.zeros(grid.shape, bool)
    np.testing.assert_array_equal(read_band(href, grid, none), read_onto(href, grid))


def test_a_kept_block_is_not_read_again_and_serves_another_grid(tmp_path: Path) -> None:
    href = _tiled(tmp_path / "band.tif")
    every = np.ones((8, 8), bool)
    blocks = s2.Blocks()
    one = read_band(
        href, Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 8, 8), every, blocks=blocks
    )
    assert len(blocks.kept) == 1  # the whole block, though 8 x 8 pixels were asked for
    with rasterio.open(href, "r+") as dst:
        dst.write(np.zeros((32, 32), np.uint16) + 7, 1)
    again = read_band(
        href, Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 8, 8), every, blocks=blocks
    )
    np.testing.assert_array_equal(again, one)
    # a grid shifted within the block
    shifted = Grid(s2.CRS, s2.WEST + 40, s2.NORTH - 40, 10.0, 8, 8)
    moved = read_band(href, shifted, every, blocks=blocks)
    assert moved[0, 0] == 4 * 32 + 4 + 1  # from the kept block, not the 7 now on disk
    assert read_band(href, shifted, every)[0, 0] == 7  # no store: what the file holds


def test_a_pass_observes_a_pixel_once_however_many_tiles_hold_it(
    tmp_path: Path,
) -> None:
    big = s2.clear_strip(tmp_path, "S2A_big", 0, 30, 0.5)  # 2/3
    small = s2.clear_strip(tmp_path, "S2A_small", 20, 40, 0.3)  # 1/2
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, s2.SIZE, s2.SIZE)
    out = tmp_path / "c.tif"
    used = build_composite(
        passes([small, big]), grid, index_pass(grid, [("nir", "red")]), out
    )
    assert used == 1
    with rasterio.open(out) as src:
        mean, count = src.read(1), src.read(2)
    np.testing.assert_array_equal(count, 1)
    # the overlap (20-30) comes from the tile that sees most of the grid clear
    np.testing.assert_allclose(mean[:, :30], 2 / 3, rtol=1e-3)
    np.testing.assert_allclose(mean[:, 30:], 1 / 2, rtol=1e-3)


def test_scenes_are_one_pass_only_by_their_datatake(tmp_path: Path) -> None:
    a, b = s2.scenes(tmp_path)  # no datatake: each is its own pass
    assert passes([a, b]) == [[a], [b]]
    c, d = (
        {**a, "properties": a["properties"] | {"s2:datatake_id": "t"}},
        {
            **b,
            "properties": b["properties"] | {"s2:datatake_id": "t"},
        },
    )
    assert passes([c, d]) == [[c, d]]


ONE_PIXEL = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 1, 1)


def _one(value: float) -> list[Any]:
    return [(np.array([[value]]), np.array([[True]]))]


def test_a_slow_pass_does_not_stop_the_others_and_only_so_many_wait(
    tmp_path: Path,
) -> None:
    started: list[int] = []
    looked = threading.Event()
    while_stuck: list[int] = []

    def scene(i: int) -> list[Any]:
        started.append(i)
        if i == 0:
            assert looked.wait(5)  # stuck until the passes behind it were counted
        return _one(float(i))

    def look() -> None:
        deadline = time.monotonic() + 5
        while len(started) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.1)  # a fifth would start now, were it allowed to
        while_stuck.extend(started)
        looked.set()

    looking = threading.Thread(target=look)
    looking.start()
    build_composite(list(range(8)), ONE_PIXEL, scene, tmp_path / "c.tif", reads=2)
    looking.join()
    # 2 being read and 2 read and waiting, behind the stuck one: no fewer, no fifth
    assert sorted(while_stuck) == [0, 1, 2, 3]


def test_passes_finished_out_of_order_give_the_same_bytes(tmp_path: Path) -> None:
    # sums that depend on the order: in this one the mean is 0.84375, reversed 1.0
    values = [1e16, 1.0, -1e16, 1.0, 0.5, 0.25, 3.0, 2.0]

    def late_first(i: int) -> list[Any]:
        time.sleep(0.02 * (len(values) - i))
        return _one(values[i])

    build_composite(range(8), ONE_PIXEL, late_first, tmp_path / "busy.tif", reads=4)
    build_composite(
        range(8), ONE_PIXEL, lambda i: _one(values[i]), tmp_path / "one.tif", reads=1
    )
    with (
        rasterio.open(tmp_path / "busy.tif") as a,
        rasterio.open(tmp_path / "one.tif") as b,
    ):
        assert a.read(1)[0, 0] == np.float32(0.84375)
        assert a.read().tobytes() == b.read().tobytes()


def test_a_cancelled_run_reads_no_further_pass(tmp_path: Path) -> None:
    started: list[int] = []
    cancelled = threading.Event()

    def scene(i: int) -> list[Any]:
        started.append(i)
        if i == 1:
            cancelled.set()
        return _one(1.0)

    # the run's probe is bound to the thread that builds, as the orchestrator binds it
    with bind_abort_check(cancelled.is_set), pytest.raises(IndicatorAbortedError):
        build_composite(list(range(40)), ONE_PIXEL, scene, tmp_path / "c.tif", reads=2)
    assert len(started) < 10


def test_a_failed_pass_stops_the_passes_not_yet_started(tmp_path: Path) -> None:
    started: list[int] = []

    def scene(i: int) -> list[Any]:
        started.append(i)
        time.sleep(0.05 if i == 0 else 0.3)
        if i == 0:
            raise OSError("no connection")
        return _one(1.0)

    with pytest.raises(OSError, match="no connection"):
        build_composite(list(range(8)), ONE_PIXEL, scene, tmp_path / "c.tif", reads=2)
    assert 3 not in started


def test_a_larger_grid_reads_fewer_passes_at_once() -> None:
    assert composite._concurrent_reads(2_000_000, 32) == 32
    assert composite._concurrent_reads(30_000_000, 32) == 3  # 3,000 km² at 10 m
    assert composite._concurrent_reads(30_000_000, 32, layers=2) == 2
    assert composite._concurrent_reads(10_000_000_000, 32) == 1
    assert composite._concurrent_reads(2_000_000, composite.DEFAULT_READS) == 6
    # 32 passes up to 3.2 million pixels with one layer, 2.4 million with two
    assert composite._concurrent_reads(3_190_000, 32) == 32
    assert composite._concurrent_reads(3_200_000, 32) == 31
    assert composite._concurrent_reads(2_440_000, 32, layers=2) == 32
    assert composite._concurrent_reads(2_450_000, 32, layers=2) == 31
    # urban heat as measured: London's box at 40 m, Tallinn's season at 10 m
    assert composite._concurrent_reads(1_803_296, 32, layers=2) == 32
    assert composite._concurrent_reads(6_356_640, 32, layers=2) == 12
