"""The streaming composite behind the green-space NDVI (ADR 0019)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from ghsci.imagery import composite
from ghsci.imagery.composite import (
    SCL_EXCLUDED,
    MeanComposite,
    build_composite,
    clear_pixels,
    normalised_difference,
)
from ghsci.imagery.read import Grid, read_band, read_onto
from ghsci.imagery.sentinel2 import index_pass, passes
from tests._support import sentinel2 as s2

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


class _Blocks:
    """A ``ghsci.caching.Cache`` of blocks."""

    def __init__(self) -> None:
        self.kept: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        return self.kept.get(key)

    def set(self, key: str, value: bytes, timeout: int | None = None) -> bool:
        self.kept[key] = value
        return True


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
    blocks = _Blocks()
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


def _tile(
    tmp: Path, name: str, west: int, east: int, ndvi_nir: float
) -> dict[str, Any]:
    """A tile clear from column ``west`` to ``east`` of the fixture's square, cloud
    elsewhere, in one datatake. NDVI is ``(nir - 0.1) / (nir + 0.1)``."""
    scl = np.full((s2.SIZE, s2.SIZE), 9)
    scl[:, west:east] = 4
    full = np.ones((s2.SIZE, s2.SIZE))
    item = s2._item(tmp, name, scl, ndvi_nir * full, 0.1 * full, full)
    item["properties"]["s2:datatake_id"] = "take"
    return item


def test_a_pass_observes_a_pixel_once_however_many_tiles_hold_it(
    tmp_path: Path,
) -> None:
    big = _tile(tmp_path, "S2A_big", 0, 30, 0.5)  # 2/3
    small = _tile(tmp_path, "S2A_small", 20, 40, 0.3)  # 1/2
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


def test_a_slow_scene_holds_back_what_is_read_next(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(composite, "_MAX_READS", 2)
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 1, 1)
    started: list[int] = []
    second_done = threading.Event()
    seen_by_second: list[int] = []

    def scene(i: int) -> list[Any]:
        started.append(i)
        if i == 0:
            assert second_done.wait(5)
        if i == 1:
            time.sleep(0.05)
            seen_by_second.extend(started)
            second_done.set()
        return [(np.array([[float(i)]]), np.array([[True]]))]

    build_composite([0, 1, 2, 3], grid, scene, tmp_path / "c.tif")
    assert 2 not in seen_by_second  # at most 2 unadded scenes, however fast the others


def test_a_larger_grid_reads_fewer_scenes_at_once() -> None:
    assert composite._concurrent_reads(2_000_000) == composite._MAX_READS
    assert composite._concurrent_reads(30_000_000) == 5  # 3,000 km² at 10 m
    assert composite._concurrent_reads(10_000_000_000) == 1
