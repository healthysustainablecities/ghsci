"""Legacy's satellite inputs of the heat index as Earth Engine evaluated them, rule by
rule, on synthetic scenes (``ghsci.imagery.legacy_heat``, ADR 0019, heat's
``legacy_open`` route)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from shapely.geometry import box

from ghsci.imagery import legacy_grid, legacy_heat, planetary
from ghsci.imagery.ee_emulation import Points
from ghsci.imagery.layers import Layer as LayerFile
from ghsci.spatial.geo import reproject_coordinates
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

#: Landsat scenes of 64 pixels: 1,920 m, four blocks of 960 m.
SIZE = 64
BLOCK = 32
LST = s2.LANDSAT_LST_DN * 0.00341802 + 149.0 - 273.15
#: The centres of the four blocks, north-west first.
BLOCKS = Points(
    *np.meshgrid(
        [s2.WEST + 480.0, s2.WEST + 1440.0], [s2.NORTH - 480.0, s2.NORTH - 1440.0]
    ),
    s2.CRS,
    1000.0,
)
GRIDS = {"cells": BLOCKS}
NW, NE, SW, SE = (0, 0), (0, 1), (1, 0), (1, 1)
#: Earth Engine's own level rule, which ``levels`` replaces in most tests.
THE_RULE = legacy_heat.pyramid_factor


@pytest.fixture(autouse=True)
def levels(monkeypatch: pytest.MonkeyPatch) -> None:
    """The levels a 1 km request reads. A level's top is set by the image's size, and
    a test scene is too small to have one."""
    monkeypatch.setattr(planetary, "signed", lambda href: href)
    monkeypatch.setattr(
        legacy_heat,
        "pyramid_factor",
        lambda native, size, crs, points: {10: 64, 20: 32, 30: 32, 60: 8}[
            round(native)
        ],
    )


def _scene(tmp_path: Path, **bands: np.ndarray) -> dict[str, Any]:
    return s2.landsat_scene(tmp_path, size=SIZE, **bands)


def _quality(*flagged: tuple[int, int, int]) -> np.ndarray:
    """``QA_PIXEL`` clear but for ``(row, column, bit)``."""
    qa = np.zeros((SIZE, SIZE), np.uint16)
    for row, col, bit in flagged:
        qa[row, col] = 1 << bit
    return qa


def test_the_cells_sit_on_multiples_of_1_km_and_the_lattice_on_its_degree() -> None:
    region = box(500_200.0, 5_000_300.0, 502_700.0, 5_001_900.0)
    grids = legacy_grid.grids(region, region.buffer(1600.0), s2.CRS)
    cells, lattice = grids["cells"], grids["lattice"]
    assert (cells.crs, cells.res) == (s2.CRS, 1000.0)
    # the buffer runs from 498,600 to 504,300 east, and from 4,998,700 to 5,003,500 north
    assert cells.x[0].tolist() == [498_500.0 + 1000 * i for i in range(7)]
    assert cells.y[:, 0].tolist() == [5_003_500.0 - 1000 * i for i in range(6)]
    assert (lattice.crs, lattice.res) == ("EPSG:4326", legacy_grid.DEGREE_KM)
    steps = lattice.x[0] / legacy_grid.DEGREE_KM - 0.5
    np.testing.assert_allclose(steps, np.round(steps), atol=1e-6)
    west, south, east, north = s2.utm_box(
        200, 2700
    ).bounds  # rough: the lattice is wider
    assert lattice.x.min() < west and lattice.x.max() > east
    assert lattice.y.max() > north


def test_cells_sit_on_the_metric_crs() -> None:
    # Las Palmas's metric CRS is EPSG:5635, not UTM: legacy's squares are its multiples
    region = box(3_020_150.0, 1_950_420.0, 3_026_700.0, 1_957_010.0)
    cells = legacy_grid.grids(region, region.buffer(1600.0), "EPSG:5635")["cells"]
    assert cells.crs == "EPSG:5635"
    for centres in (cells.x, cells.y):
        corners = centres - 500.0
        np.testing.assert_array_equal(corners % 1000.0, 0.0)


def test_small_region_gets_100m_grids() -> None:
    side = 24.9**0.5 * 1000
    small = box(500_000.0, 5_000_000.0, 500_000.0 + side, 5_000_000.0 + side)
    assert legacy_grid.scale_m(small) == 100.0
    side = 25.0**0.5 * 1000
    large = box(500_000.0, 5_000_000.0, 500_000.0 + side, 5_000_000.0 + side)
    assert legacy_grid.scale_m(large) == 1000.0
    grids = legacy_grid.grids(small, small.buffer(1600.0), s2.CRS, scale_m=100.0)
    assert grids["cells"].res == 100.0
    assert grids["lattice"].res == pytest.approx(legacy_grid.DEGREE_KM / 10)
    np.testing.assert_array_equal((grids["cells"].x - 50.0) % 100.0, 0.0)


def test_legacys_grids_carry_their_grid() -> None:
    region = box(500_200.0, 5_000_300.0, 502_700.0, 5_001_900.0)
    for points in legacy_grid.grids(region, region.buffer(1600.0), s2.CRS).values():
        g = legacy_grid.grid_of(points)
        assert (g.crs, g.res) == (points.crs, points.res)
        assert g.shape == points.x.shape
        np.testing.assert_array_equal(g.centres()[0], points.x)
        np.testing.assert_array_equal(g.centres()[1], points.y)


def test_points_without_a_grid_have_none() -> None:
    points = Points(np.zeros((1, 1)), np.zeros((1, 1)), s2.CRS, 10.0)
    assert points.grid is None
    with pytest.raises(ValueError, match="not"):
        legacy_grid.grid_of(points)


def test_temperature_is_the_mean_of_a_blocks_valid_pixels_in_celsius(
    tmp_path: Path,
) -> None:
    thermal = np.full((SIZE, SIZE), s2.LANDSAT_LST_DN, np.uint16)
    thermal[:BLOCK, : BLOCK // 2] = 0  # no value in the west half of the first block
    thermal[:BLOCK, BLOCK // 2 : BLOCK] = 40000
    thermal[BLOCK:, BLOCK:] = 0  # none at all in the last
    lst, mask = legacy_heat.landsat_scene(_scene(tmp_path, thermal=thermal), GRIDS)[
        "lst"
    ]["cells"]
    assert lst[NW] == pytest.approx(40000 * 0.00341802 + 149.0 - 273.15)
    assert lst[NE] == pytest.approx(LST) and lst[SW] == pytest.approx(LST)
    assert np.isnan(lst[SE])
    assert mask.tolist() == [[0.5, 1.0], [1.0, 0.0]]  # half the first block has a value


def test_a_cloud_at_a_blocks_top_left_pixel_masks_the_block(tmp_path: Path) -> None:
    scene = _scene(tmp_path, qa=_quality((0, BLOCK, 3)))
    layers = legacy_heat.landsat_scene(scene, GRIDS)
    assert layers["lst"]["cells"][1].tolist() == [[1.0, 0.0], [1.0, 1.0]]
    assert layers["albedo"]["cells"][1].tolist() == [[1.0, 0.0], [1.0, 1.0]]


def test_a_cloud_elsewhere_in_the_block_masks_nothing(tmp_path: Path) -> None:
    scene = _scene(tmp_path, qa=_quality((5, BLOCK + 8, 3), (BLOCK + 1, 1, 3)))
    assert legacy_heat.landsat_scene(scene, GRIDS)["lst"]["cells"][1].all()


def test_water_is_not_masked_as_in_legacy(tmp_path: Path) -> None:
    scene = _scene(tmp_path, qa=np.full((SIZE, SIZE), 1 << 7, np.uint16))
    layers = legacy_heat.landsat_scene(scene, GRIDS)
    assert layers["lst"]["cells"][1].all() and layers["albedo"]["cells"][1].all()


@pytest.mark.parametrize("bit", [0, 1, 2, 4])  # fill, dilated cloud, cirrus, shadow
def test_temperature_is_masked_by_five_bits_and_albedo_by_cloud_alone(
    tmp_path: Path, bit: int
) -> None:
    layers = legacy_heat.landsat_scene(
        _scene(tmp_path, qa=_quality((0, 0, bit))), GRIDS
    )
    assert layers["lst"]["cells"][1][NW] == 0.0
    # fill (bit 0, the value 1) is no sample at all, so it masks both
    assert layers["albedo"]["cells"][1][NW] == (0.0 if bit == 0 else 1.0)


def test_a_saturated_top_left_pixel_masks_the_temperature(tmp_path: Path) -> None:
    radsat = np.zeros((SIZE, SIZE), np.uint16)
    radsat[BLOCK, 0] = 1
    layers = legacy_heat.landsat_scene(_scene(tmp_path, radsat=radsat), GRIDS)
    assert layers["lst"]["cells"][1].tolist() == [[1.0, 1.0], [0.0, 1.0]]
    assert layers["albedo"]["cells"][1].all()


def test_albedo_uses_legacys_constant(tmp_path: Path) -> None:
    albedo, mask = legacy_heat.landsat_scene(_scene(tmp_path), GRIDS)["albedo"]["cells"]
    reflectance = s2.LANDSAT_SR_DN * 2.75e-05 - 0.2
    # the weights add to 1.016; legacy's constant is ten times the published one
    np.testing.assert_allclose(albedo, (1.016 * reflectance - 0.018) / 1.016, rtol=1e-9)
    assert mask.all()


def test_a_point_off_the_scene_has_no_value(tmp_path: Path) -> None:
    beyond = Points(
        np.array([[s2.WEST - 500.0, s2.WEST + 480.0]]),
        np.array([[s2.NORTH - 480.0, s2.NORTH - 480.0]]),
        s2.CRS,
        1000.0,
    )
    lst, mask = legacy_heat.landsat_scene(_scene(tmp_path), {"cells": beyond})["lst"][
        "cells"
    ]
    assert np.isnan(lst[0, 0]) and mask.tolist() == [[0.0, 1.0]]


def test_the_lattice_reads_a_finer_level_than_the_cells_where_it_is_narrower(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Near Tallinn, with the level rule itself: a 1 km cell reads Landsat's 960 m
    level and the lattice in degrees, about 500 m wide there, its 480 m level. The top
    level comes from the scene's real size, which the item states."""
    monkeypatch.setattr(legacy_heat, "pyramid_factor", THE_RULE)
    crs, west, north, size = "EPSG:32635", 369_990.0, 6_590_010.0, 128
    rng = np.random.default_rng(0)
    thermal = rng.integers(40000, 50000, (size, size)).astype(np.uint16)
    scene = s2.landsat_scene(
        tmp_path, size=size, thermal=thermal, west=west, north=north, crs=crs
    )
    scene["properties"]["proj:shape"] = [7701, 7701]
    cells = Points(
        *np.meshgrid(
            west + 480.0 + 960 * np.arange(4), north - 480.0 - 960 * np.arange(4)
        ),
        crs,
        1000.0,
    )
    lon, lat = reproject_coordinates(
        west + 240.0 + 480 * np.arange(8),
        np.full(8, north - 240.0),
        src_crs=crs,
        dst_crs="EPSG:4326",
    )
    lattice = Points(
        np.array([lon]), np.array([lat]), "EPSG:4326", legacy_grid.DEGREE_KM
    )
    layers = legacy_heat.landsat_scene(scene, {"cells": cells, "lattice": lattice})
    celsius = thermal * 0.00341802 + 149.0 - 273.15
    np.testing.assert_allclose(
        layers["lst"]["cells"][0], celsius.reshape(4, 32, 4, 32).mean(axis=(1, 3))
    )
    np.testing.assert_allclose(
        layers["lst"]["lattice"][0][0],
        celsius.reshape(8, 16, 8, 16).mean(axis=(1, 3))[0],
    )


def test_a_landsat_scene_masked_at_every_sample_reads_no_other_band(
    tmp_path: Path,
) -> None:
    """Cloud at each block's top-left pixel: no block counts for either layer, so only
    the two quality bands are read."""
    corners = [(r, c, 3) for r in (0, BLOCK) for c in (0, BLOCK)]
    scene, blocks = _scene(tmp_path, qa=_quality(*corners)), s2.Blocks()
    layers = legacy_heat.landsat_scene(scene, GRIDS, blocks=blocks)
    assert (
        not layers["lst"]["cells"][1].any() and not layers["albedo"]["cells"][1].any()
    )
    assert np.isnan(layers["lst"]["cells"][0]).all()
    read = {Path(key.split("|")[0]).name for key in blocks.kept}
    assert read == {"LC09_T1_qa_pixel.tif", "LC09_T1_qa_radsat.tif"}


def test_a_second_scene_read_downloads_nothing(tmp_path: Path) -> None:
    scene, blocks = _scene(tmp_path), s2.Blocks()
    first = legacy_heat.landsat_scene(scene, GRIDS, blocks=blocks)
    kept = len(blocks.kept)
    for asset in scene["assets"].values():
        s2.blank(asset["href"])
    again = legacy_heat.landsat_scene(scene, GRIDS, blocks=blocks)
    assert kept == len(blocks.kept) == len(scene["assets"])
    for layer in ("lst", "albedo"):
        np.testing.assert_array_equal(
            first[layer]["cells"][0], again[layer]["cells"][0]
        )
        np.testing.assert_array_equal(
            first[layer]["cells"][1], again[layer]["cells"][1]
        )


# ---------------------------------------------------------------- Sentinel-2

#: A tile of 256 pixels of 10 m: 2,560 m, four 640 m blocks a side.
TILE = 256
#: The centres of the 640 m blocks of the tile's first row, and of its second.
SIXTEEN = Points(
    *np.meshgrid(
        s2.WEST + 320.0 + 640.0 * np.arange(4), s2.NORTH - 320.0 - 640.0 * np.arange(4)
    ),
    s2.CRS,
    1000.0,
)


def _tile(tmp_path: Path, size: int = TILE, name: str = "S2B_b") -> dict[str, Any]:
    """A clear tile: near infrared 0.4, red 0.2 and short-wave infrared 0.3, but in
    its first 640 m block, whose west half is 0.6 and 0.1 and east half 0.2 and 0.3."""
    nir, red = np.full((size, size), 0.4), np.full((size, size), 0.2)
    nir[:64, :32], red[:64, :32] = 0.6, 0.1
    nir[:64, 32:64], red[:64, 32:64] = 0.2, 0.3
    full = np.full((size, size), 1.0)
    return s2._item(tmp_path, name, 4 * full, nir, red, 0.3 * full)


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The public bucket: ``S2B_b``'s mask flags the tile's first 180 m. Returns the
    addresses asked for."""
    asked: list[str] = []
    get = s2.fake_bucket({s2.classi_key("S2B_b"): s2.classi(west_flagged=True)})

    def counted(url: str, **kwargs: Any) -> httpx.Response:
        asked.append(url)
        return get(url, **kwargs)

    monkeypatch.setattr(httpx, "get", counted)
    return asked


def test_the_indices_are_those_of_the_640_m_block_means(
    tmp_path: Path, bucket: list[str]
) -> None:
    layers = legacy_heat.sentinel2_scene(_tile(tmp_path), {"cells": SIXTEEN})
    assert layers is not None
    ndvi, ndbi = layers["ndvi"]["cells"][0], layers["ndbi"]["cells"][0]
    # everywhere the means are 0.4, 0.2 and 0.3; in the first block too, where the
    # mean of its two halves' own NDVI would be 0.257
    np.testing.assert_allclose(ndvi, (0.4 - 0.2) / (0.4 + 0.2), atol=2e-4)
    np.testing.assert_allclose(ndbi, (0.3 - 0.4) / (0.3 + 0.4), atol=2e-4)


def test_a_flag_at_the_480_m_blocks_corner_masks_the_point(
    tmp_path: Path, bucket: list[str]
) -> None:
    """The flags are read at their own top level, 480 m: the first 640 m block's centre
    is in the flag block whose top-left pixel is cloud; its neighbours' are not."""
    layers = legacy_heat.sentinel2_scene(_tile(tmp_path), {"cells": SIXTEEN})
    assert layers is not None
    expected = np.ones((4, 4))
    expected[0, 0] = 0.0
    for index in ("ndvi", "ndbi"):
        np.testing.assert_array_equal(layers[index]["cells"][1], expected)


def test_each_sentinel2_band_asks_the_level_rule_with_its_own_pixels(
    tmp_path: Path, bucket: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The top level depends on how many pixels the band has across the tile: the
    flags' 60 m pixels are a sixth of the red band's, and asked with the red band's
    count they would be read at 960 m, not 480 m."""
    asked: set[tuple[float, int]] = set()

    def rule(native: float, size: int, crs: str, points: Points) -> int:
        asked.add((native, size))
        return {10: 64, 20: 32, 60: 8}[round(native)]

    monkeypatch.setattr(legacy_heat, "pyramid_factor", rule)
    legacy_heat.sentinel2_scene(_tile(tmp_path), {"cells": SIXTEEN})
    assert asked == {(10.0, TILE), (20.0, TILE // 2), (60.0, round(TILE / 6))}


def test_a_scene_flagged_at_every_point_reads_no_band(
    tmp_path: Path, bucket: list[str]
) -> None:
    """Every point here is in the flag block whose top-left pixel is cloud."""
    near = Points(
        np.array([[s2.WEST + 100.0, s2.WEST + 300.0]]),
        np.array([[s2.NORTH - 100.0, s2.NORTH - 300.0]]),
        s2.CRS,
        1000.0,
    )
    blocks = s2.Blocks()
    layers = legacy_heat.sentinel2_scene(
        _tile(tmp_path), {"cells": near}, blocks=blocks
    )
    assert layers is not None
    for index in ("ndvi", "ndbi"):
        values, mask = layers[index]["cells"]
        assert np.isnan(values).all() and not mask.any()
    assert list(blocks.kept) == [f"qa60|{s2.product_uri('S2B_b')}"]


def test_a_scene_in_the_empty_period_masks_nothing(
    tmp_path: Path, bucket: list[str]
) -> None:
    tile = _tile(tmp_path)
    tile["properties"]["datetime"] = "2023-06-01T10:00:00Z"
    layers = legacy_heat.sentinel2_scene(tile, {"cells": SIXTEEN})
    assert layers is not None and layers["ndvi"]["cells"][1].all()
    assert bucket == []


def test_a_scene_with_no_mask_file_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(httpx, "get", s2.fake_bucket({}))
    assert legacy_heat.sentinel2_scene(_tile(tmp_path), {"cells": SIXTEEN}) is None


def test_a_block_at_the_tiles_edge_averages_what_the_tile_has(
    tmp_path: Path, bucket: list[str]
) -> None:
    """A tile of 2,400 m: its fourth block is 480 m wide. A point in that block has its
    mean, even 100 m past the tile, as the level's pixel reaches there; a point in the
    next block has nothing."""
    points = Points(
        np.array([[s2.WEST + 2160.0, s2.WEST + 2500.0, s2.WEST + 2700.0]]),
        np.array([[s2.NORTH - 960.0] * 3]),
        s2.CRS,
        1000.0,
    )
    layers = legacy_heat.sentinel2_scene(_tile(tmp_path, size=240), {"cells": points})
    assert layers is not None
    ndvi, mask = layers["ndvi"]["cells"]
    assert ndvi[0, :2] == pytest.approx([1 / 3, 1 / 3], abs=2e-4) and np.isnan(
        ndvi[0, 2]
    )
    assert mask.tolist() == [
        [0.75, 0.75, 0.0]
    ]  # 480 m of the 640 m block are in the tile


def test_the_bands_come_from_the_40_m_level_through_the_store(
    tmp_path: Path, bucket: list[str]
) -> None:
    tile, blocks = _tile(tmp_path), s2.Blocks()
    first = legacy_heat.sentinel2_scene(tile, {"cells": SIXTEEN}, blocks=blocks)
    kept = set(blocks.kept)
    levels = {
        Path(key.split("|")[0]).name.split("_")[-1]: key.split("|")[1]
        for key in kept
        if not key.startswith("qa60|")
    }
    # the 10 m bands' second smaller copy, the 20 m band's first: both 40 m
    assert levels == {"red.tif": "1", "nir.tif": "1", "swir16.tif": "0"}
    assert f"qa60|{s2.product_uri('S2B_b')}" in kept
    asked = len(bucket)
    for asset in ("red", "nir", "swir16"):
        s2.blank(tile["assets"][asset]["href"])
    again = legacy_heat.sentinel2_scene(tile, {"cells": SIXTEEN}, blocks=blocks)
    assert set(blocks.kept) == kept and len(bucket) == asked
    assert first is not None and again is not None
    np.testing.assert_array_equal(first["ndvi"]["cells"][0], again["ndvi"]["cells"][0])


def test_a_level_finer_than_40_m_is_refused_naming_the_scene(
    tmp_path: Path, bucket: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(legacy_heat, "pyramid_factor", lambda *_: 2)
    with pytest.raises(ValueError, match="S2B_b"):
        legacy_heat.sentinel2_scene(_tile(tmp_path), {"cells": SIXTEEN})


# ---------------------------------------------------------------- the season


def _season(tmp_path: Path, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """One Landsat 8 scene at 30 °C, one Landsat 9 at the usual 39.9 °C, and the tile."""
    cool = np.full((SIZE, SIZE), round((30.0 + 273.15 - 149.0) / 0.00341802), np.uint16)
    scenes = [
        s2.landsat_scene(tmp_path, size=SIZE),
        s2.landsat_scene(tmp_path, size=SIZE, thermal=cool, platform="landsat-8"),
    ]
    return legacy_heat.imagery(scenes, [_tile(tmp_path)], GRIDS, **kwargs)


def test_only_landsat_8_enters_the_season(tmp_path: Path, bucket: list[str]) -> None:
    layers, details = _season(tmp_path)
    np.testing.assert_allclose(layers["lst"]["cells"][0], 30.0, atol=2e-3)
    assert details["landsat_scene_ids"] == ["LC08_T1"]
    assert details["sentinel2_scene_ids"] == ["S2B_b"]
    assert set(layers) == {"lst", "albedo", "ndvi", "ndbi"}


def test_a_scene_without_a_mask_is_counted_and_left_out(
    tmp_path: Path, bucket: list[str]
) -> None:
    (tmp_path / "other").mkdir()
    bright = _tile(tmp_path / "other", name="S2C_c")
    bright["properties"]["s2:product_uri"] = (
        "S2C_MSIL2A_20250701T100000_N0511_R022_T32TQM_c.SAFE"  # no such product
    )
    for asset in ("nir", "red"):
        s2.blank(bright["assets"][asset]["href"])  # it would change every value
    alone, _ = legacy_heat.imagery([], [_tile(tmp_path)], GRIDS)
    both, details = legacy_heat.imagery([], [bright, _tile(tmp_path)], GRIDS)
    assert details["sentinel2_scenes_without_mask"] == ["S2C_c"]
    assert details["sentinel2_scene_ids"] == ["S2B_b", "S2C_c"]
    np.testing.assert_array_equal(both["ndvi"]["cells"][0], alone["ndvi"]["cells"][0])


def test_the_layers_do_not_depend_on_the_number_of_reads(
    tmp_path: Path, bucket: list[str]
) -> None:
    one, _ = _season(tmp_path, reads=1)
    eight, _ = _season(tmp_path, reads=8)
    for layer in one:
        np.testing.assert_array_equal(one[layer]["cells"][0], eight[layer]["cells"][0])
        np.testing.assert_array_equal(one[layer]["cells"][1], eight[layer]["cells"][1])


def test_a_sensor_with_no_scene_has_no_value(tmp_path: Path, bucket: list[str]) -> None:
    layers, details = legacy_heat.imagery([], [], GRIDS)
    for layer in ("lst", "albedo", "ndvi", "ndbi"):
        values, mask = layers[layer]["cells"]
        assert (
            values.shape == BLOCKS.x.shape and np.isnan(values).all() and not mask.any()
        )
    assert details == {
        "landsat_scene_ids": [],
        "sentinel2_scene_ids": [],
        "sentinel2_scenes_without_mask": [],
    }


def test_an_abort_stops_the_season_between_scenes(
    tmp_path: Path, bucket: list[str]
) -> None:
    def aborted() -> None:
        raise RuntimeError("aborted")

    with pytest.raises(RuntimeError, match="aborted"):
        _season(tmp_path, check=aborted)


# --- albedo on top-of-atmosphere reflectance (USGS Level-1) ---------------------------

SUN_ELEVATION = 43.5
TOA = {"blue": [2e-05, -0.1], "red": [2e-05, -0.1], "nir08": [2e-05, -0.1],
       "swir16": [2e-05, -0.1], "swir22": [3e-05, -0.2]}  # fmt: skip


def _level_1(tmp_path: Path, **bands: np.ndarray) -> dict[str, Any]:
    """A Level-1 scene: the test scene's grid and bands, with the metadata file's
    coefficients, as ``usgs.Session.resolve`` gives it."""
    scene = s2.landsat_scene(tmp_path, size=SIZE, platform="landsat-8", **bands)
    scene["id"] = "LC08_L1TP_T1"
    scene["properties"] |= {"toa": TOA, "sun_elevation": SUN_ELEVATION}
    return scene


def test_top_of_atmosphere_albedo_uses_the_scenes_coefficients_and_legacys_constant(
    tmp_path: Path,
) -> None:
    albedo, mask = legacy_heat.toa_scene(_level_1(tmp_path), GRIDS)["albedo"]["cells"]
    sun = np.sin(np.radians(SUN_ELEVATION))
    weights = {
        "blue": 0.356,
        "red": 0.130,
        "nir08": 0.373,
        "swir16": 0.085,
        "swir22": 0.072,
    }
    weighted = sum(
        weight * (TOA[band][0] * s2.LANDSAT_SR_DN + TOA[band][1]) / sun
        for band, weight in weights.items()
    )
    np.testing.assert_allclose(albedo, (weighted - 0.018) / 1.016, rtol=1e-9)
    assert mask.all()


def test_top_of_atmosphere_albedo_is_masked_by_the_cloud_bit_at_a_blocks_corner(
    tmp_path: Path,
) -> None:
    qa = _quality((0, BLOCK, 3), (BLOCK, 0, 1))  # cloud at NE, dilated cloud at SW
    _, mask = legacy_heat.toa_scene(_level_1(tmp_path, qa=qa), GRIDS)["albedo"]["cells"]
    assert mask.tolist() == [[1.0, 0.0], [1.0, 1.0]]


def test_a_usgs_link_is_not_signed_as_planetary_computers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(href: str) -> str:
        raise AssertionError(f"signed {href}")

    monkeypatch.setattr(planetary, "signed", refuse)
    assert legacy_heat.toa_scene(_level_1(tmp_path), GRIDS)["albedo"]["cells"][1].all()


def test_given_level_1_scenes_the_season_takes_albedo_from_them(
    tmp_path: Path, bucket: list[str]
) -> None:
    resolved: list[str] = []

    def resolve(item: dict[str, Any]) -> dict[str, Any]:
        resolved.append(str(item["id"]))
        return item

    (tmp_path / "l1").mkdir()
    level_1 = _level_1(tmp_path / "l1")
    layers, details = _season(tmp_path, toa_items=[level_1], resolve=resolve)
    expected, _ = legacy_heat.toa_scene(level_1, GRIDS)["albedo"]["cells"]
    np.testing.assert_allclose(layers["albedo"]["cells"][0], expected)
    assert details["landsat_toa_scene_ids"] == ["LC08_L1TP_T1"]
    assert sorted(resolved) == ["LC08_L1TP_T1", "LC08_T1"]


def test_level_1_scenes_are_read_while_level_2_is(
    tmp_path: Path, bucket: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """USGS hands out one scene's links at a time: the albedo scenes must not wait for
    the temperature reads, nor hold them up."""
    import threading

    thermal_started = threading.Event()
    seen: list[bool] = []
    landsat_scene = legacy_heat.landsat_scene

    def thermal(*args: Any, **kwargs: Any) -> Any:
        thermal_started.set()
        return landsat_scene(*args, **kwargs)

    def resolve(item: dict[str, Any]) -> dict[str, Any]:
        if item["id"] == "LC08_L1TP_T1":
            seen.append(thermal_started.wait(timeout=5))
        return item

    monkeypatch.setattr(legacy_heat, "landsat_scene", thermal)
    (tmp_path / "l1").mkdir()
    _season(tmp_path, toa_items=[_level_1(tmp_path / "l1")], resolve=resolve)
    assert seen == [True]


def test_given_level_1_scenes_a_level_2_scene_needs_no_reflectance_band(
    tmp_path: Path,
) -> None:
    """A Level-2 scene from USGS carries temperature and quality files only."""
    level_2 = s2.landsat_scene(tmp_path, size=SIZE, platform="landsat-8")
    for band in ("blue", "red", "nir08", "swir16", "swir22"):
        del level_2["assets"][band]
    (tmp_path / "l1").mkdir()
    layers, _ = legacy_heat.imagery(
        [level_2], [], GRIDS, toa_items=[_level_1(tmp_path / "l1")]
    )
    np.testing.assert_allclose(layers["lst"]["cells"][0], LST, atol=2e-3)
    assert layers["albedo"]["cells"][1].all()


# --- where the method was measured --------------------------------------------------

CANARIES = box(-15.5, 28.0, -15.4, 28.2)


def test_a_region_under_25_km2_is_not_measured() -> None:
    said = legacy_grid.unmeasured(CANARIES, 24.9, 2025)
    assert said is not None and "25 km²" in said
    assert "was not checked against legacy" in said
    assert "reviewed" not in said
    assert legacy_grid.unmeasured(CANARIES, 25.0, 2025) is None


def test_north_of_the_northernmost_reference_city_is_not_measured() -> None:
    said = legacy_grid.unmeasured(box(24.5, 59.4, 24.9, 59.7), 150.0, 2025)
    assert said is not None and "59.6" in said
    assert "was not checked against legacy" in said
    assert "reviewed" not in said


def test_a_year_before_2025_is_not_measured_and_a_later_one_is() -> None:
    said = legacy_grid.unmeasured(CANARIES, 100.0, 2024)
    assert said is not None and "2025" in said
    assert legacy_grid.unmeasured(CANARIES, 100.0, 2026) is None


def test_a_region_across_a_zone_map_tile_edge_is_not_measured() -> None:
    said = legacy_grid.unmeasured(box(59.9, 25.0, 60.1, 25.2), 300.0, 2025)
    assert said is not None and "60°" in said
    assert legacy_grid.unmeasured(box(-0.3, 51.3, 0.2, 51.7), 1500.0, 2025) is not None


def test_every_out_of_range_reason_is_named() -> None:
    said = legacy_grid.unmeasured(box(24.5, 59.4, 24.6, 59.7), 10.0, 2024, 800.0)
    assert said is not None
    for reason in ("1,600 m", "25 km²", "59.6", "2025"):
        assert reason in said, reason
    assert said.count("was not checked against legacy") == 1


def test_the_reference_cities_are_measured() -> None:
    import geopandas as gpd

    fixtures = Path(__file__).parents[1] / "fixtures" / "legacy_ee"
    for city in ("lp", "olo", "wlg", "tll", "sdq", "cph", "jib"):
        region = gpd.read_file(fixtures / f"{city}_inputs.gpkg", layer="region")
        area = float(region.to_crs(region.estimate_utm_crs()).area.sum()) / 1e6
        shape = region.to_crs(4326).union_all()
        assert legacy_grid.unmeasured(shape, area, 2025) is None, city


# --- per sensor, and on file ----------------------------------------------------------

SAVED = Path(__file__).parents[1] / "fixtures" / "legacy_heat_imagery.npz"


def _scenes(tmp_path: Path) -> list[dict[str, Any]]:
    """``_season``'s two Landsat scenes."""
    cool = np.full((SIZE, SIZE), round((30.0 + 273.15 - 149.0) / 0.00341802), np.uint16)
    return [
        s2.landsat_scene(tmp_path, size=SIZE),
        s2.landsat_scene(tmp_path, size=SIZE, thermal=cool, platform="landsat-8"),
    ]


def _matches_saved(case: str, layers: dict[str, dict[str, Any]]) -> None:
    saved = np.load(SAVED)
    for layer, by_grid in layers.items():
        for grid, (values, mask) in by_grid.items():
            np.testing.assert_array_equal(
                values, saved[f"{case}/{layer}/{grid}/values"]
            )
            np.testing.assert_array_equal(mask, saved[f"{case}/{layer}/{grid}/mask"])


def test_per_sensor_seasons_match_saved_output(
    tmp_path: Path, bucket: list[str]
) -> None:
    """``tests/fixtures/legacy_heat_imagery.npz`` is the one-call ``imagery`` of these
    scenes, saved before it was split by sensor."""
    (tmp_path / "a").mkdir()
    thermal, details = legacy_heat.landsat_season(_scenes(tmp_path / "a"), GRIDS)
    optical, optical_details = legacy_heat.sentinel2_season(
        [_tile(tmp_path / "a")], GRIDS
    )
    assert set(thermal) == {"lst", "albedo"} and set(optical) == {"ndvi", "ndbi"}
    assert details == {"landsat_scene_ids": ["LC08_T1"]}
    assert optical_details["sentinel2_scene_ids"] == ["S2B_b"]
    _matches_saved("plain", thermal | optical)
    (tmp_path / "b" / "l1").mkdir(parents=True)
    with_toa, _ = legacy_heat.landsat_season(
        _scenes(tmp_path / "b"), GRIDS, toa_items=[_level_1(tmp_path / "b" / "l1")]
    )
    _matches_saved("toa", with_toa)


def test_grids_round_trip(tmp_path: Path) -> None:
    region = box(500_200.0, 5_000_300.0, 502_700.0, 5_001_900.0)
    grids = legacy_grid.grids(region, region.buffer(1600.0), s2.CRS)
    rng = np.random.default_rng(0)
    layers: dict[str, dict[str, Any]] = {}
    for key in ("lst", "albedo"):
        layers[key] = {}
        for name, points in grids.items():
            values = rng.normal(size=points.x.shape)
            mask = (rng.random(points.x.shape) > 0.3).astype(np.float64)
            values[mask == 0] = np.nan
            layers[key][name] = (values, mask)
    bands = legacy_grid.write_grids(layers, grids, tmp_path)
    assert bands == ["lst", "lst_mask", "albedo", "albedo_mask"]
    assert sorted(p.name for p in tmp_path.glob("*.tif")) == [
        "cells.tif",
        "lattice.tif",
    ]
    back = LayerFile(meta={"path": str(tmp_path / "cells.tif"), "bands": bands}).grids(
        tuple(grids)
    )
    for key, by_grid in layers.items():
        for name, (values, mask) in by_grid.items():
            np.testing.assert_array_equal(back[key][name][0], values)
            np.testing.assert_array_equal(back[key][name][1], mask)


def test_band_names_pair_each_key_with_its_mask() -> None:
    assert legacy_grid.band_names(["lst", "albedo"]) == [
        "lst",
        "lst_mask",
        "albedo",
        "albedo_mask",
    ]


def test_a_grid_file_with_other_bands_is_refused(tmp_path: Path) -> None:
    region = box(500_200.0, 5_000_300.0, 502_700.0, 5_001_900.0)
    grids = legacy_grid.grids(region, region.buffer(1600.0), s2.CRS)
    layers = {
        "lst": {
            name: (np.zeros(p.x.shape), np.ones(p.x.shape)) for name, p in grids.items()
        }
    }
    legacy_grid.write_grids(layers, grids, tmp_path)
    files = {name: tmp_path / f"{name}.tif" for name in grids}
    with pytest.raises(ValueError, match="has 2 bands, not 4"):
        legacy_grid.read_files(legacy_grid.band_names(["lst", "albedo"]), files)
