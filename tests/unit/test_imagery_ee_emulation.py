"""Earth Engine's evaluation rules, one by one, on arrays small enough to check by hand
(``ghsci.imagery.ee_emulation``; measured in the parity study, ADR 0019)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from ghsci.imagery.ee_emulation import (
    Points,
    block_reduce,
    collection_mean,
    file_at,
    in_memory,
    mode_pyramid,
    product_tags,
    pyramid_factor,
    qa60,
    raster_at,
    simplified,
)
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

UTM = "EPSG:32633"
#: Four 1 km pixels of a metric grid.
METRIC = Points(
    *np.meshgrid([500_500.0, 501_500.0], [5_001_500.0, 5_000_500.0]), UTM, 1000.0
)
DEGREE = 1000 / 111319.49079327357

#: 4 x 4 pixels of 10 m whose top-left corner is (0, 40); 0 is "no value".
PIXELS = np.arange(16.0).reshape(4, 4)
PIXELS[0, 0] = 0


def _two_blocks(**how: Any) -> tuple[np.ndarray, np.ndarray]:
    """The two 20 m blocks of the top row, at a point inside each."""
    points = Points(np.array([[5.0, 25.0]]), np.array([[35.0, 35.0]]), UTM, 20.0)
    return block_reduce(
        in_memory(PIXELS),
        (0.0, 40.0),
        10.0,
        UTM,
        2,
        points,
        valid=lambda a: a > 0,
        **how,
    )


@pytest.mark.parametrize(
    ("native", "size", "factor"),
    # Sentinel-2's 10 and 20 m bands at 640 m, its 60 m flags at their top level
    # (480 m, where the rule alone would say 960 m), Landsat at 960 m
    [(10, 10980, 64), (20, 5490, 32), (60, 1830, 8), (30, 7701, 32)],
)
def test_a_1_km_request_reads_the_level_the_study_measured(
    native: int, size: int, factor: int
) -> None:
    assert pyramid_factor(native, size, UTM, METRIC) == factor


def test_a_lattice_in_degrees_far_north_reads_a_finer_level() -> None:
    """At 59.4° N a pixel of a thousandth of the equator's degree-kilometre is 1,001 m
    by 509 m: 33.4 by 17.0 Landsat pixels."""
    north = Points(
        *np.meshgrid([24.7, 24.7 + DEGREE], [59.4, 59.4 - DEGREE]), "EPSG:4326", DEGREE
    )
    assert pyramid_factor(30, 7701, "EPSG:32635", north) == 16
    assert pyramid_factor(10, 10980, "EPSG:32635", north) == 64


def test_a_request_finer_than_the_source_reads_its_own_pixels() -> None:
    fine = Points(np.array([[500_005.0]]), np.array([[5_000_005.0]]), UTM, 10.0)
    assert pyramid_factor(30, 7701, UTM, fine) == 1


def test_a_block_is_the_mean_of_its_valid_pixels_counted_from_the_origin() -> None:
    """Earth Engine's mean pyramid: the mean of the valid pixels, masked by their
    share of the block (the mean of their masks)."""
    values, mask = _two_blocks(how="mean")
    assert values.tolist() == [[(1 + 4 + 5) / 3, (2 + 3 + 6 + 7) / 4]]
    assert mask.tolist() == [[0.75, 1.0]]


def test_a_sampled_block_is_its_top_left_pixel() -> None:
    values, mask = _two_blocks(how="sample")
    assert np.isnan(values[0, 0]) and values[0, 1] == 2.0
    assert mask.tolist() == [[0.0, 1.0]]


def test_a_point_past_the_raster_has_no_value() -> None:
    points = Points(
        np.array([[-15.0, 5.0, 55.0]]), np.array([[35.0, 75.0, 5.0]]), UTM, 20
    )
    values, mask = block_reduce(
        in_memory(PIXELS),
        (0.0, 40.0),
        10.0,
        UTM,
        2,
        points,
        how="mean",
        valid=lambda a: a > 0,
    )
    assert np.isnan(values).all() and not mask.any()


def test_a_block_at_the_rasters_edge_averages_the_pixels_it_has() -> None:
    """Blocks of 3 on 4 pixels: the second holds one column."""
    points = Points(np.array([[35.0]]), np.array([[35.0]]), UTM, 30.0)
    values, _ = block_reduce(
        in_memory(PIXELS),
        (0.0, 40.0),
        10.0,
        UTM,
        3,
        points,
        how="mean",
        valid=lambda a: a > 0,
    )
    assert values[0, 0] == pytest.approx((3 + 7 + 11) / 3)


def test_points_in_another_crs_find_their_block() -> None:
    from pyproj import Transformer

    west, north = 500_000.0, 5_000_040.0
    lon, lat = Transformer.from_crs(UTM, "EPSG:4326", always_xy=True).transform(
        [west + 5, west + 25], [north - 5, north - 5]
    )
    points = Points(np.array([lon]), np.array([lat]), "EPSG:4326", DEGREE)
    values, _ = block_reduce(
        in_memory(PIXELS),
        (west, north),
        10.0,
        UTM,
        2,
        points,
        how="mean",
        valid=lambda a: a > 0,
    )
    assert values[0].tolist() == [(1 + 4 + 5) / 3, (2 + 3 + 6 + 7) / 4]


def test_a_collection_mean_counts_each_image_with_a_value_once() -> None:
    """Equal weights, whatever the share of a block an image has: what reproduces
    legacy's temperature and albedo on the seven reference cities (a weighted mean
    moved them by up to 7.7 °C). The mask is the largest."""
    a = (np.array([1.0, np.nan, 5.0]), np.array([1.0, 1.0, 0.0]))
    b = (np.array([3.0, 4.0, 7.0]), np.array([0.5, 1.0, 0.0]))
    values, mask = collection_mean([a, b])
    assert values[:2].tolist() == [2.0, 4.0]
    assert np.isnan(values[2])
    assert mask.tolist() == [1.0, 1.0, 0.0]


def test_an_empty_collection_is_refused() -> None:
    with pytest.raises(ValueError, match="no image"):
        collection_mean([])


@pytest.fixture
def scene(tmp_path: Path) -> dict[str, Any]:
    """Scene ``S2B_b``, whose mask flags the west of the square."""
    return next(item for item in s2.scenes(tmp_path) if item["id"] == "S2B_b")


def _bucket(monkeypatch: pytest.MonkeyPatch, objects: dict[str, bytes]) -> list[str]:
    """The public bucket holding ``objects``; returns every address asked of it."""
    asked: list[str] = []
    get = s2.fake_bucket(objects)

    def counted(url: str, **kwargs: Any) -> httpx.Response:
        asked.append(url)
        return get(url, **kwargs)

    monkeypatch.setattr(httpx, "get", counted)
    return asked


def _flagged_west() -> dict[str, bytes]:
    return {s2.classi_key("S2B_b"): s2.classi(west_flagged=True)}


def test_the_flags_are_the_two_bands_as_bits(
    scene: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _bucket(monkeypatch, _flagged_west())
    flags = qa60(scene)
    assert flags is not None and flags.shape == (7, 7) and flags.dtype == np.int32
    # opaque cloud to 120 m, cirrus to 180 m, clear east of it
    assert flags[3].tolist() == [1024, 1024, 2048, 0, 0, 0, 0]


def test_a_scene_in_the_empty_period_has_no_flag_and_asks_nothing(
    scene: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _bucket(monkeypatch, _flagged_west())
    scene["properties"]["datetime"] = "2023-06-01T10:00:00Z"
    flags = qa60(scene)
    assert flags is not None and flags.shape == (7, 7) and not flags.any()
    assert asked == []


def test_a_scene_with_no_mask_file_has_none(
    scene: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _bucket(monkeypatch, {})
    assert qa60(scene) is None


def test_a_second_ask_lists_and_downloads_nothing(
    scene: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked, blocks = _bucket(monkeypatch, _flagged_west()), s2.Blocks()
    first = qa60(scene, blocks=blocks)
    once = len(asked)
    again = qa60(scene, blocks=blocks)
    assert once == 2  # the listing and the file
    assert len(asked) == once
    assert first is not None and again is not None
    np.testing.assert_array_equal(first, again)


def test_a_missing_mask_is_asked_for_again(
    scene: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bucket can receive a scene after the catalogue lists it: a store that
    remembered "none" would leave the scene out on that machine for good."""
    asked, blocks = _bucket(monkeypatch, {}), s2.Blocks()
    assert qa60(scene, blocks=blocks) is None
    once = len(asked)
    assert qa60(scene, blocks=blocks) is None
    assert len(asked) == 2 * once > 0
    assert blocks.kept == {}


def test_a_mask_file_that_cannot_be_read_is_not_kept(
    scene: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    damaged = dict.fromkeys(_flagged_west(), b"not a JPEG 2000 file")
    _bucket(monkeypatch, damaged)
    blocks = s2.Blocks()
    with pytest.raises(rasterio.errors.RasterioIOError):
        qa60(scene, blocks=blocks)
    assert blocks.kept == {}


def test_without_a_store_each_ask_goes_to_the_bucket(
    scene: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _bucket(monkeypatch, _flagged_west())
    qa60(scene)
    qa60(scene)
    assert len(asked) == 4


def test_the_region_is_simplified_by_50_m() -> None:
    from shapely.geometry import Polygon

    # a 40 m notch goes, a 60 m one stays
    notched = Polygon(
        [(0, 0), (1000, 0), (1000, 500), (1000, 1000), (500, 1040), (0, 1000)]
    )
    assert len(simplified(notched).exterior.coords) == 5
    kept = Polygon([(0, 0), (1000, 0), (1000, 1000), (500, 1060), (0, 1000)])
    assert len(simplified(kept).exterior.coords) == 6


def _mode(pixels: list[list[int]], factor: int) -> tuple[float, float]:
    """The one block of ``factor`` pixels a side that ``pixels`` is, at its centre."""
    zones = np.array(pixels, np.uint8)
    size = float(zones.shape[0])
    point = Points(np.array([size / 2]), np.array([size / 2]), UTM, 1.0)
    value, mask = mode_pyramid(in_memory(zones), (0.0, size), 1.0, factor, point, UTM)
    return float(value[0]), float(mask[0])


def test_a_parent_takes_the_value_most_of_its_valid_children_have() -> None:
    assert _mode([[3, 3], [5, 0]], 2) == (3.0, 1.0)


def test_a_tie_goes_to_the_first_child() -> None:
    assert _mode([[5, 3], [3, 5]], 2) == (5.0, 1.0)
    assert _mode([[0, 3], [5, 0]], 2) == (3.0, 1.0)


def test_weights_carry_up_the_levels() -> None:
    """One quadrant of four 7s against three quadrants of a single 9 each: three
    children say 9, but they stand for three pixels and the 7 for four."""
    pixels = [[7, 7, 9, 0], [7, 7, 0, 0], [9, 0, 9, 0], [0, 0, 0, 0]]
    assert _mode(pixels, 4) == (7.0, 1.0)


def test_a_block_with_no_zone_has_no_value() -> None:
    value, mask = _mode([[0, 0], [0, 0]], 2)
    assert np.isnan(value) and mask == 0.0


def test_a_mode_block_past_the_image_has_no_value() -> None:
    outside = Points(np.array([-5.0, 1.0]), np.array([1.0, 1.0]), UTM, 1.0)
    value, mask = mode_pyramid(
        in_memory(np.full((2, 2), 4, np.uint8)), (0.0, 2.0), 1.0, 2, outside, UTM
    )
    assert np.isnan(value[0]) and mask[0] == 0.0
    assert (value[1], mask[1]) == (4.0, 1.0)


# --- any raster at legacy's cells -------------------------------------------------------

#: 100 m pixels, the west and north edges at (500,000, 5,001,000): a 1 km request reads
#: blocks of 8 a side.
FINE = from_origin(500_000.0, 5_001_000.0, 100.0, 100.0)
CENTRE = Points(np.array([500_400.0]), np.array([5_000_600.0]), UTM, 1000.0)


def test_a_finer_raster_is_read_as_its_block_mean() -> None:
    pixels = np.arange(256.0).reshape(16, 16)
    pixels[0, 0] = np.nan  # no value: left out of its block
    value, mask = raster_at(
        in_memory(pixels), FINE, UTM, 1 << 20, {"cells": CENTRE}, valid=np.isfinite
    )["cells"]
    assert value[0] == pytest.approx(np.nanmean(pixels[:8, :8]))
    assert mask[0] == 63 / 64  # its share of valid pixels


def test_a_whole_products_pyramid_is_not_capped_by_a_small_cut() -> None:
    """Earth Engine builds the pyramid over the whole asset: read as a 16-pixel image,
    the same pixels stop at their own level."""
    pixels = np.arange(256.0).reshape(16, 16)
    cut = raster_at(in_memory(pixels), FINE, UTM, 16, {"g": CENTRE}, valid=np.isfinite)
    assert cut["g"][0][0] == pixels[4, 4]


def test_a_cut_of_a_product_is_read_on_the_products_pyramid(tmp_path: Path) -> None:
    """A clip whose tags name its product reads that product's level and blocks: here
    the cut starts one pixel in from the product's corner, so the block at CENTRE
    holds 7 x 7 of the cut's pixels, not its first 8 x 8."""
    pixels = np.arange(256.0, dtype=np.float32).reshape(16, 16)
    path = tmp_path / "cut.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=16,
        height=16,
        count=1,
        dtype="float32",
        crs=UTM,
        transform=from_origin(500_100.0, 5_000_900.0, 100.0, 100.0),
    ) as dst:
        dst.write(pixels, 1)
        dst.update_tags(**product_tags(1 << 20, (500_000.0, 5_001_000.0)))
    value, mask = file_at(path, {"g": CENTRE})["g"]
    assert value[0] == pytest.approx(pixels[:7, :7].mean())
    assert mask[0] == 49 / 64


def test_a_file_is_read_with_nothing_past_its_edges(tmp_path: Path) -> None:
    path = tmp_path / "p.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=2,
        height=1,
        count=1,
        dtype="float32",
        crs=UTM,
        transform=from_origin(500_000.0, 5_001_000.0, 1000.0, 1000.0),
        nodata=-1.0,
    ) as dst:
        dst.write(np.array([[0.0, -1.0]], np.float32), 1)
    points = Points(
        np.array([500_500.0, 501_500.0, 502_500.0]),
        np.array([5_000_500.0] * 3),
        UTM,
        1000.0,
    )
    value, mask = file_at(path, {"cells": points})["cells"]
    np.testing.assert_array_equal(value, [0.0, np.nan, np.nan])  # 0 is a value
    np.testing.assert_array_equal(mask, [1.0, 0.0, 0.0])
