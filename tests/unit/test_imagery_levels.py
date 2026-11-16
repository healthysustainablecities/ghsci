"""Sentinel-2 read at a stored level, on each tile's own pixels (green index at 40 m)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.windows import Window

from ghsci.imagery.read import Grid, read_band, read_window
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
