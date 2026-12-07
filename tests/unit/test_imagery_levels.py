"""Sentinel-2 read at a stored level, on each tile's own pixels (green index at 40 m)."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from rasterio.windows import Window

from ghsci.imagery import read as reading
from ghsci.imagery import sentinel2
from ghsci.imagery.composite import build_composite
from ghsci.imagery.grid import Grid
from ghsci.imagery.read import (
    common_grid,
    pixels_from,
    read_band,
    read_window,
    tile_window,
)
from ghsci.imagery.sentinel2 import covering_grid, index_pass_on_tiles, passes
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


def _level1(href: str) -> np.ndarray:
    with rasterio.open(href) as src:
        return src.read(1).reshape(128, 4, 128, 4).mean(axis=(1, 3))


def _opens_at_a_level(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every open that asks for a level, as it happens."""
    asked: list[int] = []
    real = rasterio.open

    def counting(*args: Any, **kwargs: Any) -> Any:
        if "overview_level" in kwargs:
            asked.append(kwargs["overview_level"])
        return real(*args, **kwargs)

    monkeypatch.setattr(rasterio, "open", counting)
    return asked


def test_a_level_1_read_is_the_mean_of_each_4_by_4_block(tmp_path: Path) -> None:
    href = s2.averaged_band(tmp_path / "band.tif")
    got = read_window(href, Window(0, 0, 128, 128), level=1)
    np.testing.assert_array_equal(got, _level1(href))
    assert got.dtype == np.uint16


def test_a_window_ends_at_the_files_edge(tmp_path: Path) -> None:
    href = s2.averaged_band(tmp_path / "band.tif")
    got = read_window(href, Window(120, 60, 16, 8), level=1)  # 8 columns past the edge
    np.testing.assert_array_equal(got[:, :8], _level1(href)[60:68, 120:128])
    assert not got[:, 8:].any()


def test_only_the_blocks_of_a_level_holding_a_wanted_pixel_are_read(
    tmp_path: Path,
) -> None:
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    where = np.zeros((128, 128), bool)
    where[100, 5] = True  # the 64 px block at the bottom left, and no other
    got = read_window(href, Window(0, 0, 128, 128), where, level=1, blocks=blocks)
    assert list(blocks.kept) == [f"{href}|1|64|0"]
    np.testing.assert_array_equal(got[64:, :64], _level1(href)[64:, :64])
    assert not got[:64].any() and not got[:, 64:].any()


def test_the_levels_of_a_file_keep_their_own_blocks(tmp_path: Path) -> None:
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    corner = Window(0, 0, 64, 64)
    native = read_window(href, corner, blocks=blocks)
    copy = read_window(href, corner, level=1, blocks=blocks)
    assert set(blocks.kept) == {f"{href}|0|0", f"{href}|1|0|0"}
    assert not np.array_equal(native, copy)
    s2.blank(href)  # were a block read again, it would hold nothing
    np.testing.assert_array_equal(read_window(href, corner, blocks=blocks), native)
    np.testing.assert_array_equal(
        read_window(href, corner, level=1, blocks=blocks), copy
    )


def test_a_block_kept_by_read_band_serves_a_read_with_no_level(tmp_path: Path) -> None:
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 64, 64)
    on_grid = read_band(href, grid, np.ones(grid.shape, bool), blocks=blocks)
    s2.blank(href)
    np.testing.assert_array_equal(
        read_window(href, Window(0, 0, 64, 64), blocks=blocks), on_grid
    )


def test_a_file_that_declares_no_average_copies_is_refused_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    href = s2.averaged_band(tmp_path / "band.tif", declared=False)
    asked = _opens_at_a_level(monkeypatch)
    with pytest.raises(ValueError, match=r"band\.tif.*average"):
        read_window(href, Window(0, 0, 8, 8), level=1)
    assert asked == [1]
    assert read_window(href, Window(0, 0, 8, 8)).all()  # its own pixels need none


def test_a_file_with_no_such_level_is_refused_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    href = s2._tif(tmp_path / "plain.tif", np.ones((8, 8), np.uint16))
    asked = _opens_at_a_level(monkeypatch)
    with pytest.raises(ValueError, match=r"plain\.tif.*level 1"):
        read_window(href, Window(0, 0, 2, 2), level=1)
    assert asked == [1]


def test_gdals_own_declaration_counts(tmp_path: Path) -> None:
    path = tmp_path / "cog.tif"
    with rasterio.open(
        path,
        "w",
        driver="COG",
        width=64,
        height=64,
        count=1,
        dtype="uint16",
        crs=s2.CRS,
        transform=from_origin(s2.WEST, s2.NORTH, 10, 10),
        blocksize=16,
        overview_resampling="average",
    ) as dst:
        dst.write(np.full((64, 64), 4000, np.uint16), 1)
    got = read_window(str(path), Window(0, 0, 16, 16), level=1)
    np.testing.assert_array_equal(got, 4000)


def test_a_kept_block_of_the_wrong_length_is_read_again(tmp_path: Path) -> None:
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    blocks.kept[f"{href}|1|0|0"] = b"short"
    got = read_window(href, Window(0, 0, 64, 64), level=1, blocks=blocks)
    np.testing.assert_array_equal(got, _level1(href)[:64, :64])
    assert len(blocks.kept[f"{href}|1|0|0"]) == 64 * 64 * 2


def _reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int, int, int]]:
    """Every read of an open file, as it happens: top row, left column, height, width."""
    asked: list[tuple[int, int, int, int]] = []
    real = reading._open_at

    class Watched:
        def __init__(self, src: Any) -> None:
            self.src = src

        def __getattr__(self, name: str) -> Any:
            return getattr(self.src, name)

        def __enter__(self) -> Watched:
            return self

        def __exit__(self, *exc: object) -> None:
            self.src.close()

        def read(self, band: int, window: Window) -> Any:
            asked.append((window.row_off, window.col_off, window.height, window.width))
            return self.src.read(band, window=window)

    monkeypatch.setattr(
        reading, "_open_at", lambda href, level: Watched(real(href, level))
    )
    return asked


def test_the_missing_blocks_along_a_row_are_asked_for_in_one_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blocks side by side are one stretch of the file: one request, not one each. Rows
    are not asked for together: GDAL opens a connection for each at once, and a large
    window then takes hundreds."""
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    want = _level1(href)
    asked = _reads(monkeypatch)
    got = read_window(href, Window(8, 8, 100, 100), level=1, blocks=blocks)
    rows = [(0, 0, 64, 128), (64, 0, 64, 128)]  # two 64 px blocks each
    assert asked == rows
    np.testing.assert_array_equal(got, want[8:108, 8:108])
    s2.blank(href)  # each block was kept as itself: read again, it would hold nothing
    whole = read_window(href, Window(0, 0, 128, 128), level=1, blocks=blocks)
    np.testing.assert_array_equal(whole, want)
    assert asked == rows


def test_a_block_not_wanted_or_already_kept_ends_the_read_of_its_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    with rasterio.open(href) as src:  # the 20 m copy: four 64 px blocks a row
        want = src.read(1).reshape(256, 2, 256, 2).mean(axis=(1, 3))[:64]
    blocks.kept[f"{href}|0|0|192"] = want[:, 192:].astype(np.uint16).tobytes()
    where = np.ones((64, 256), bool)
    where[:, 64:128] = False  # no pixel of the second block
    asked = _reads(monkeypatch)
    got = read_window(href, Window(0, 0, 256, 64), where, level=0, blocks=blocks)
    assert asked == [(0, 0, 64, 64), (0, 128, 64, 64)]  # the first, then the third
    want[:, 64:128] = 0
    np.testing.assert_array_equal(got, want)
    assert set(blocks.kept) == {f"{href}|0|0|{col}" for col in (0, 128, 192)}


def test_blocks_of_two_rows_are_never_one_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read as one run, the second would be kept as the pixels beside the first, and a
    kept block never expires."""
    href, blocks = s2.averaged_band(tmp_path / "band.tif"), s2.Blocks()
    whole = _level1(href)
    where = np.zeros((128, 128), bool)
    where[:64, :64] = where[64:, 64:] = True  # the top left and bottom right blocks
    asked = _reads(monkeypatch)
    got = read_window(href, Window(0, 0, 128, 128), where, level=1, blocks=blocks)
    assert asked == [(0, 0, 64, 64), (64, 64, 64, 64)]
    want = np.where(where, whole, 0)
    np.testing.assert_array_equal(got, want)
    assert blocks.kept == {
        f"{href}|1|{at}|{at}": whole[at:, at:][:64, :64].astype(np.uint16).tobytes()
        for at in (0, 64)
    }


GRID_40 = Grid(s2.CRS, s2.WEST, s2.NORTH, 40.0, 10, 10)
BOUNDS = s2.utm_box(0, 400).bounds


def _scene(name: str, west: float, north: float, crs: str = s2.CRS) -> dict[str, Any]:
    """A scene as far as a grid needs it: its CRS and its tile's corner."""
    scl = {"proj:transform": [20, 0, west, 0, -20, north], "proj:shape": [5490, 5490]}
    return {"id": name, "properties": {"proj:code": crs}, "assets": {"scl": scl}}


def test_a_grid_sits_on_the_corner_it_is_given() -> None:
    bounds = (500_005.0, 4_999_990.0, 500_390.0, 5_000_395.0)
    assert Grid.covering(s2.CRS, bounds, 40.0) == Grid(
        s2.CRS, 500_000.0, 5_000_400.0, 40.0, 10, 11
    )
    assert Grid.covering(s2.CRS, bounds, 40.0, corner=(20.0, 20.0)) == Grid(
        s2.CRS, 499_980.0, 5_000_420.0, 40.0, 11, 11
    )


def test_the_grid_takes_the_corner_most_scenes_of_its_crs_share() -> None:
    scenes = [
        _scene("a", 499_980.0, 5_100_000.0),
        _scene("b", 499_980.0, 5_100_000.0),
        _scene("c", 399_960.0, 5_100_000.0),
        _scene("x", 199_960.0, 5_100_000.0, "EPSG:32633"),
        _scene("y", 199_960.0, 5_100_000.0, "EPSG:32633"),
    ]
    grid = covering_grid(scenes, BOUNDS, 40.0)
    # (0, 0) is the commonest corner overall, (20, 0) the commonest in the grid's CRS
    assert (grid.crs, grid.west % 40, grid.north % 40) == (s2.CRS, 20.0, 0.0)
    assert grid.west <= s2.WEST and grid.north >= s2.NORTH
    at_20 = covering_grid(scenes, BOUNDS, 20.0)
    assert (at_20.west % 20, at_20.north % 20) == (0.0, 0.0)


def test_a_tie_goes_to_the_smaller_offsets_east_first() -> None:
    scenes = [
        _scene("a", 499_980.0, 5_100_000.0),  # (20, 0)
        _scene("b", 399_960.0, 5_100_020.0),  # (0, 20)
        _scene("c", 499_980.0, 5_100_020.0),  # (20, 20)
    ]
    grid = covering_grid(scenes, BOUNDS, 40.0)
    assert (grid.west % 40, grid.north % 40) == (0.0, 20.0)


@pytest.mark.parametrize("field", ["proj:transform", "proj:shape"])
def test_a_scene_without_its_corner_or_its_size_is_named(field: str) -> None:
    scene = _scene("S2A_bare", 399_960.0, 5_100_000.0)
    del scene["assets"]["scl"][field]
    with pytest.raises(ValueError, match=rf"S2A_bare.*{field}"):
        covering_grid([scene], BOUNDS, 40.0)


def test_a_raster_on_the_grids_pixels_is_taken_by_a_slice() -> None:
    rows, cols = pixels_from(GRID_40, s2.CRS, s2.WEST - 80, s2.NORTH + 120)
    assert rows.shape == (10, 1) and cols.shape == (1, 10)
    assert rows.ravel().tolist() == list(range(3, 13))
    assert cols.ravel().tolist() == list(range(2, 12))


def test_a_raster_20_m_off_gives_the_pixel_holding_the_north_west_quarter() -> None:
    rows, cols = pixels_from(GRID_40, s2.CRS, s2.WEST - 20, s2.NORTH + 20)
    assert rows.ravel().tolist() == cols.ravel().tolist() == list(range(10))
    rows, cols = pixels_from(GRID_40, s2.CRS, s2.WEST + 20, s2.NORTH - 20)
    assert rows.ravel().tolist() == cols.ravel().tolist() == list(range(-1, 9))


def test_a_raster_of_another_zone_gives_the_pixel_holding_the_centre() -> None:
    west, north = s2.zone33_corner()
    rows, cols = pixels_from(GRID_40, "EPSG:32633", west, north)
    assert rows.shape == cols.shape == GRID_40.shape
    to33 = Transformer.from_crs(s2.CRS, "EPSG:32633", always_xy=True)
    for i, j in ((0, 0), (7, 3), (9, 9)):
        x, y = to33.transform(s2.WEST + 40 * (j + 0.5), s2.NORTH - 40 * (i + 0.5))
        assert (rows[i, j], cols[i, j]) == (
            int((north - y) // 40),
            int((x - west) // 40),
        )


NDVI = [("nir", "red")]
FULL = np.ones((s2.SIZE, s2.SIZE))


@pytest.mark.parametrize(("res", "lost"), [(40.0, 2), (20.0, 2), (10.0, 8)])
def test_a_pixel_is_clear_only_when_every_class_under_it_is(
    tmp_path: Path, res: float, lost: int
) -> None:
    scl = np.full((s2.SIZE, s2.SIZE), 4)
    # neither is the first class under its 40 m pixel: taking one class of the four
    # would call both pixels clear
    scl[2:4, 2:4] = 9  # one cloudy class, the last under the 40 m pixel (0, 0)
    scl[2:4, 4:6] = 0  # one class with no data, the third under the 40 m pixel (0, 1)
    item = s2._item(tmp_path, "S2A_m", scl, 0.5 * FULL, 0.1 * FULL, FULL)
    side = round(400 / res)
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, res, side, side)
    layers = index_pass_on_tiles(grid, NDVI)([item])
    assert layers is not None
    ((ndvi, usable),) = layers
    over_the_cloud = int(20 // res)  # the grid pixel holding the tile's point (20, 20)
    assert not usable[over_the_cloud, over_the_cloud]
    assert usable.sum() == side * side - lost
    np.testing.assert_allclose(ndvi[usable], 2 / 3, rtol=1e-3)


def test_a_pass_observes_a_pixel_once_at_40_m(tmp_path: Path) -> None:
    big = s2.clear_strip(tmp_path, "S2A_big", 0, 32, 0.5)  # 2/3
    small = s2.clear_strip(tmp_path, "S2A_small", 16, 40, 0.3)  # 1/2
    out = tmp_path / "c.tif"
    used = build_composite(
        passes([small, big]), GRID_40, index_pass_on_tiles(GRID_40, NDVI), out
    )
    assert used == 1
    with rasterio.open(out) as src:
        mean, count = src.read(1), src.read(2)
    np.testing.assert_array_equal(count, 1)
    np.testing.assert_allclose(mean[:, :8], 2 / 3, rtol=1e-3)
    np.testing.assert_allclose(mean[:, 8:], 1 / 2, rtol=1e-3)


def test_a_tile_20_m_off_lands_by_its_north_west_quarter_mask_and_values_together(
    tmp_path: Path,
) -> None:
    number = np.arange(100).reshape(10, 10)  # the tile's 40 m pixels
    k = number.repeat(4, 0).repeat(4, 1)  # on its 10 m pixels
    nir = 0.2 + 0.005 * k
    item = s2._item(
        tmp_path,
        "S2A_off",
        np.where(k == 34, 9, 4),
        nir,
        0.1 * FULL,
        nir,
        west=s2.WEST - 20,
        north=s2.NORTH + 20,
    )
    layers = index_pass_on_tiles(GRID_40, NDVI)([item])
    assert layers is not None
    ((ndvi, usable),) = layers
    # grid pixel (i, j) takes tile pixel (i, j), the one holding its north-west quarter
    np.testing.assert_array_equal(usable, number != 34)
    want = (0.1 + 0.005 * number) / (0.3 + 0.005 * number)
    np.testing.assert_allclose(ndvi[usable], want[usable], atol=1e-4)


def test_a_tile_of_another_zone_lands_by_nearest_pixel_mask_and_values_together(
    tmp_path: Path,
) -> None:
    west, north = s2.zone33_corner()
    k = np.arange(225).reshape(15, 15).repeat(4, 0).repeat(4, 1)
    rows, cols = pixels_from(GRID_40, "EPSG:32633", west, north)
    source = rows * 15 + cols  # the tile's 40 m pixel each grid pixel takes
    cloudy = int(source[5, 5])
    nir = 0.2 + 0.002 * k
    item = s2._item(
        tmp_path,
        "S2A_east",
        np.where(k == cloudy, 9, 4),
        nir,
        np.full(k.shape, 0.1),
        nir,
        west=west,
        north=north,
        crs="EPSG:32633",
    )
    layers = index_pass_on_tiles(GRID_40, NDVI)([item])
    assert layers is not None
    ((ndvi, usable),) = layers
    np.testing.assert_array_equal(usable, source != cloudy)
    want = (0.1 + 0.002 * source) / (0.3 + 0.002 * source)
    np.testing.assert_allclose(ndvi[usable], want[usable], atol=1e-4)


def test_a_tile_with_no_pixel_on_the_grid_is_never_opened(tmp_path: Path) -> None:
    near = s2.clear_strip(tmp_path, "S2A_near", 0, 40, 0.5)
    far = s2._item(
        tmp_path,
        "S2A_far",
        np.full((s2.SIZE, s2.SIZE), 4),
        0.3 * FULL,
        0.1 * FULL,
        FULL,
        west=s2.WEST + 100_000,  # 100 km east
    )
    for asset in far["assets"].values():
        asset["href"] = str(tmp_path / "missing.tif")
    read = index_pass_on_tiles(GRID_40, NDVI)
    np.testing.assert_equal(read([near, far]), read([near]))


def test_past_a_tiles_edge_nothing_is_seen_and_another_tile_fills_it(
    tmp_path: Path,
) -> None:
    wide = Grid(s2.CRS, s2.WEST - 80, s2.NORTH, 40.0, 12, 10)  # 2 columns west of it
    here = s2.clear_strip(tmp_path, "S2A_here", 0, 40, 0.5)  # 2/3
    layers = index_pass_on_tiles(wide, NDVI)([here])
    assert layers is not None
    assert not layers[0][1][:, :2].any() and layers[0][1][:, 2:].all()
    left = s2._item(
        tmp_path,
        "S2A_left",
        np.full((s2.SIZE, s2.SIZE), 4),
        0.3 * FULL,
        0.1 * FULL,
        FULL,
        west=s2.WEST - 400,
    )
    left["properties"]["s2:datatake_id"] = "take"
    layers = index_pass_on_tiles(wide, NDVI)([here, left])
    assert layers is not None
    ((ndvi, usable),) = layers
    assert usable.all()
    np.testing.assert_allclose(ndvi[:, :2], 1 / 2, rtol=1e-3)
    np.testing.assert_allclose(ndvi[:, 2:], 2 / 3, rtol=1e-3)


def test_a_second_read_of_a_pass_downloads_no_block(tmp_path: Path) -> None:
    items, blocks = s2.scenes(tmp_path), s2.Blocks()
    read = index_pass_on_tiles(GRID_40, NDVI, blocks=blocks)
    first = [read([item]) for item in items]
    kept = dict(blocks.kept)
    for item in items:
        for asset in ("scl", "nir", "red"):
            s2.blank(item["assets"][asset]["href"])
    np.testing.assert_equal([read([item]) for item in items], first)
    assert blocks.kept == kept


def test_a_band_that_holds_no_such_level_is_named(tmp_path: Path) -> None:
    item = s2.clear_strip(tmp_path, "S2A_x", 0, 40, 0.5)
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, 80.0, 5, 5)
    with pytest.raises(ValueError, match=r"S2A_x.*nir.*80"):
        index_pass_on_tiles(grid, NDVI)([item])


def test_a_pass_reads_only_the_band_blocks_holding_a_pixel_to_use(
    tmp_path: Path,
) -> None:
    size = 512  # 5.12 km: four 64 px blocks at the 40 m level
    scl = np.full((size, size), 4)
    scl[:, size // 2 :] = 9  # cloud over the east half: the two east blocks
    full = np.ones((size, size))
    with rasterio.Env(GDAL_TIFF_OVR_BLOCKSIZE=64):
        item = s2._item(tmp_path, "S2A_wide", scl, 0.5 * full, 0.1 * full, full)
    grid, blocks = Grid(s2.CRS, s2.WEST, s2.NORTH, 40.0, 128, 128), s2.Blocks()
    layers = index_pass_on_tiles(grid, NDVI, blocks=blocks)([item])
    assert layers is not None
    assert layers[0][1][:, :64].all() and not layers[0][1][:, 64:].any()
    for band in ("nir", "red"):
        href = item["assets"][band]["href"]
        assert {key for key in blocks.kept if key.startswith(href)} == {
            f"{href}|1|0|0",
            f"{href}|1|64|0",
        }


def test_a_10_m_grid_off_the_classifications_pixels_takes_the_class_over_it(
    tmp_path: Path,
) -> None:
    k = np.arange(s2.SIZE * s2.SIZE).reshape(s2.SIZE, s2.SIZE)
    scl = np.full((s2.SIZE, s2.SIZE), 4)
    scl[4:6, 6:8] = 9  # the 20 m class (2, 3)
    nir = 0.2 + 0.0005 * k
    item = s2._item(tmp_path, "S2A_odd", scl, nir, 0.1 * FULL, FULL)
    # one 10 m pixel inside the tile each way: half a classification pixel
    grid = Grid(s2.CRS, s2.WEST + 10, s2.NORTH - 10, 10.0, 20, 20)
    layers = index_pass_on_tiles(grid, NDVI)([item])
    assert layers is not None
    ((ndvi, usable),) = layers
    clear = np.ones((20, 20), bool)
    clear[3:5, 5:7] = False  # the tile's pixels (4-5, 6-7), one row and one column on
    np.testing.assert_array_equal(usable, clear)
    source = k[1:21, 1:21]
    want = (0.1 + 0.0005 * source) / (0.3 + 0.0005 * source)
    np.testing.assert_allclose(ndvi[usable], want[usable], atol=1e-9)


def test_a_pass_names_a_tile_without_its_corner(tmp_path: Path) -> None:
    item = s2.clear_strip(tmp_path, "S2A_bare", 0, 40, 0.5)
    del item["assets"]["scl"]["proj:transform"]
    with pytest.raises(ValueError, match=r"S2A_bare.*proj:transform"):
        index_pass_on_tiles(GRID_40, NDVI)([item])


def test_a_band_without_its_pixel_size_is_named(tmp_path: Path) -> None:
    item = s2.clear_strip(tmp_path, "S2A_x", 0, 40, 0.5)
    del item["assets"]["nir"]["proj:transform"]
    with pytest.raises(ValueError, match=r"S2A_x.*nir.*proj:transform"):
        index_pass_on_tiles(GRID_40, NDVI)([item])


def test_a_common_grid_takes_the_corner_most_lattices_share() -> None:
    on_15 = ("EPSG:32630", 406485.0, 3309915.0, 100, 100)
    on_0 = ("EPSG:32630", 406500.0, 3309900.0, 100, 100)
    grid = common_grid([on_15, on_15, on_0], (-4.0, 29.80, -3.99, 29.81), 30.0)
    assert (grid.crs, grid.west % 30, grid.north % 30) == ("EPSG:32630", 15.0, 15.0)


def test_a_tile_that_holds_no_pixel_of_the_grid_has_no_window() -> None:
    grid = Grid("EPSG:32632", 500_000.0, 5_000_400.0, 40.0, 10, 10)
    far = ("EPSG:32632", 600_000.0, 5_000_400.0, 10, 10)
    assert tile_window(grid, far) is None


def test_a_tile_on_the_grids_pixels_is_a_slice_of_it() -> None:
    grid = Grid("EPSG:32632", 500_000.0, 5_000_400.0, 40.0, 10, 10)
    found = tile_window(grid, (grid.crs, grid.west - 80, grid.north + 40, 20, 20))
    assert found is not None
    rows, cols, inside, window = found
    assert inside.all() and (window.col_off, window.row_off) == (2, 1)
    assert rows.ravel().tolist() == list(range(10))
    assert cols.ravel().tolist() == list(range(10))


def _together(monkeypatch: pytest.MonkeyPatch, wanted: Callable[..., bool]) -> None:
    """Every read ``wanted`` waits for one other: read one after the other, they time
    out."""
    gate = threading.Barrier(2, timeout=5)
    real = sentinel2.read_window

    def read(href: str, *args: Any, **kwargs: Any) -> Any:
        if wanted(href, kwargs):
            gate.wait()
        return real(href, *args, **kwargs)

    monkeypatch.setattr(sentinel2, "read_window", read)


def test_the_bands_of_a_tile_are_read_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tile = s2.clear_strip(tmp_path, "S2A_t", 0, 40, 0.5)
    _together(monkeypatch, lambda href, kwargs: kwargs.get("level") is not None)
    assert index_pass_on_tiles(GRID_40, NDVI)([tile]) is not None


def test_the_classifications_of_a_pass_are_read_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    big = s2.clear_strip(tmp_path, "S2A_big", 0, 32, 0.5)
    small = s2.clear_strip(tmp_path, "S2A_small", 16, 40, 0.3)
    _together(monkeypatch, lambda href, kwargs: href.endswith("_scl.tif"))
    assert index_pass_on_tiles(GRID_40, NDVI)([small, big]) is not None


def _reading_threads(monkeypatch: pytest.MonkeyPatch) -> list[threading.Thread]:
    """The thread of every read, as it happens."""
    by: list[threading.Thread] = []
    real = sentinel2.read_window

    def read(*args: Any, **kwargs: Any) -> Any:
        by.append(threading.current_thread())
        return real(*args, **kwargs)

    monkeypatch.setattr(sentinel2, "read_window", read)
    return by


def test_a_thread_reads_for_one_pass_after_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A thread keeps its connection: a pass on new threads opens new ones."""
    first = s2.clear_strip(tmp_path, "S2A_a", 0, 40, 0.5)
    second = s2.clear_strip(tmp_path, "S2A_b", 0, 40, 0.5)
    by = _reading_threads(monkeypatch)
    a_pass = index_pass_on_tiles(GRID_40, NDVI)
    assert a_pass([first]) is not None
    before = set(by)
    by.clear()
    assert a_pass([second]) is not None
    assert before & set(by)


def test_the_reading_threads_end_with_the_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tile = s2.clear_strip(tmp_path, "S2A_t", 0, 40, 0.5)
    by = _reading_threads(monkeypatch)
    a_pass = index_pass_on_tiles(GRID_40, NDVI)
    assert a_pass([tile]) is not None
    del a_pass
    for thread in set(by):
        thread.join(5)
        assert not thread.is_alive()


def test_a_pass_reads_on_no_more_threads_than_the_limit_allows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    big = s2.clear_strip(tmp_path, "S2A_big", 0, 32, 0.5)
    small = s2.clear_strip(tmp_path, "S2A_small", 16, 40, 0.3)
    monkeypatch.setattr(sentinel2, "_readers", lambda: 1)
    by = _reading_threads(monkeypatch)
    assert index_pass_on_tiles(GRID_40, NDVI)([small, big]) is not None
    assert len(by) > 2  # two classifications at least, then the bands
    assert len(set(by)) == 1


def test_a_failed_build_leaves_no_reading_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = s2.clear_strip(tmp_path, "S2A_good", 0, 40, 0.5)
    bare = s2.clear_strip(tmp_path, "S2A_bare", 0, 40, 0.5)
    del bare["assets"]["scl"]["proj:transform"]
    by = _reading_threads(monkeypatch)
    with pytest.raises(ValueError, match="S2A_bare"):
        build_composite(
            [[good], [bare]],
            GRID_40,
            index_pass_on_tiles(GRID_40, NDVI),
            tmp_path / "c.tif",
            reads=1,
        )
    assert by  # the first pass was read
    for thread in set(by):
        thread.join(5)
        assert not thread.is_alive()


class _Limits:
    """How many files a process may hold open, as ``resource`` says and sets it. No
    limit is -1, as on Linux; ``most`` is what the system gives any process."""

    RLIMIT_NOFILE = 8
    RLIM_INFINITY = -1

    def __init__(self, soft: int, hard: int, most: int | None) -> None:
        self.soft, self.hard, self.most = soft, hard, most

    def getrlimit(self, which: int) -> tuple[int, int]:
        return self.soft, self.hard

    def setrlimit(self, which: int, limits: tuple[int, int]) -> None:
        if self.most is not None and limits[0] > self.most:
            raise ValueError("not allowed to raise maximum limit")
        self.soft = limits[0]


@pytest.mark.parametrize(
    ("soft", "hard", "most", "readers", "then"),
    [
        (256, -1, None, 128, 896),  # a macOS shell: more is asked for, and given
        (256, 4096, None, 128, 896),
        (256, 256, None, 21, 256),  # no more to be had: the threads that fit
        (512, 512, None, 64, 512),
        (256, -1, 800, 21, 256),  # asked and refused: the same
        (1024, 1024, None, 128, 1024),  # a Linux service: enough, nothing asked
        (-1, -1, None, 128, -1),  # no limit
    ],
)
def test_as_many_threads_read_as_the_process_may_hold_files_open(
    monkeypatch: pytest.MonkeyPatch,
    soft: int,
    hard: int,
    most: int | None,
    readers: int,
    then: int,
) -> None:
    limits = _Limits(soft, hard, most)
    monkeypatch.setitem(sys.modules, "resource", limits)
    assert sentinel2._readers() == readers
    assert limits.soft == then


def test_where_no_limit_can_be_asked_every_thread_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "resource", None)  # Windows: the import fails
    assert sentinel2._readers() == 4 * sentinel2.MAX_READS


def test_passes_asking_for_a_tile_together_work_out_its_pixels_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tile = s2.clear_strip(tmp_path, "S2A_t", 0, 40, 0.5)
    real = sentinel2.tile_window
    worked_out: list[int] = []

    def slow(*args: Any) -> Any:
        worked_out.append(1)
        time.sleep(0.05)
        return real(*args)

    monkeypatch.setattr(sentinel2, "tile_window", slow)
    a_pass = index_pass_on_tiles(GRID_40, NDVI)
    with ThreadPoolExecutor(4) as pool:
        assert None not in list(pool.map(a_pass, [[tile]] * 4))
    assert len(worked_out) == 1
