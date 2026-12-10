"""The legacy heat method's other inputs, rule by rule
(``ghsci.imagery.legacy_heat_inputs``; measured in the parity study, ADR 0019)."""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from ghsci.imagery import lcz
from ghsci.imagery import legacy_heat_inputs as inputs
from ghsci.imagery.ee_emulation import Points

pytestmark = pytest.mark.unit

PX = inputs.LCZ_PIXEL
WEST, NORTH = inputs.EE_LCZ_ORIGINS[0], inputs.EE_LCZ_NORTH


def _zones(tmp_path: Path, pixels: np.ndarray, *, columns_west_of_origin: int) -> str:
    path = tmp_path / "lcz.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=pixels.shape[1],
        height=pixels.shape[0],
        count=1,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_origin(WEST - columns_west_of_origin * PX, NORTH, PX, PX),
    ) as dst:
        dst.write(pixels.astype(np.uint8), 1)
    return str(path)


def _at(column: float, row: float = 0.5) -> Points:
    """One point, ``column`` and ``row`` pixels from Earth Engine's origin."""
    return Points(
        np.array([WEST + column * PX]), np.array([NORTH - row * PX]), "EPSG:4326", PX
    )


def test_blocks_are_counted_from_earth_engines_origin_not_the_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file starts three pixels west of the origin. From the origin, the point's
    block of two is the file's columns 5 and 6, both zone 6. Counted from the file's
    corner it would be columns 4 and 5, a tie the first child, zone 2, wins."""
    monkeypatch.setattr(inputs, "pyramid_factor", lambda *_: 2)
    pixels = np.full((4, 12), 6)
    pixels[:, :5] = 2
    href = _zones(tmp_path, pixels, columns_west_of_origin=3)
    value, mask = inputs.zone_rank({"cells": _at(2.5)}, 10.0, href=href)["cells"]
    assert (value[0], mask[0]) == (lcz.RANK[6], 1.0)


def test_the_rank_is_the_shared_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inputs, "pyramid_factor", lambda *_: 1)
    href = _zones(tmp_path, np.array([[17, 15, 0, 8]]), columns_west_of_origin=0)
    points = Points(
        WEST + (np.arange(4) + 0.5) * PX, np.full(4, NORTH - 0.5 * PX), "EPSG:4326", PX
    )
    value, mask = inputs.zone_rank({"cells": points}, 0.5, href=href)["cells"]
    np.testing.assert_array_equal(value, [1.0, 17.0, np.nan, 13.0])
    np.testing.assert_array_equal(mask, [1.0, 1.0, 0.0, 1.0])


def test_each_grid_reads_its_own_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = []

    def rule(native: float, size: int, crs: str, points: Points) -> int:
        asked.append((native, size, crs, points))
        return 1 if points.res == PX else 2

    monkeypatch.setattr(inputs, "pyramid_factor", rule)
    pixels = np.array([[3, 3, 5, 5], [3, 3, 5, 5]])
    href = _zones(tmp_path, pixels, columns_west_of_origin=0)
    fine, coarse = _at(2.5), Points(*(_at(2.5).x, _at(2.5).y), "EPSG:4326", 2 * PX)
    found = inputs.zone_rank({"cells": coarse, "lattice": fine}, 0.5, href=href)
    assert [(a[0], a[1], a[2]) for a in asked] == [(PX, 10**9, "EPSG:4326")] * 2
    assert [a[3] for a in asked] == [coarse, fine]
    assert found["cells"][0][0] == found["lattice"][0][0] == lcz.RANK[5]


def test_the_origin_is_the_tile_of_the_regions_longitude() -> None:
    assert inputs.origin_of(-15.4) == (inputs.EE_LCZ_ORIGINS[-60], NORTH)
    assert inputs.origin_of(174.8) == (inputs.EE_LCZ_ORIGINS[120], NORTH)
    assert inputs.origin_of(17.2) == (0.0, NORTH)


UTM = "EPSG:32628"


def _component(tmp_path: Path, name: str, pixels: list[list[float]]) -> Path:
    """A deprivation layer of half-degree pixels whose top-left corner is (-16, 29);
    -1 is its NoData."""
    path = tmp_path / f"{name}.tif"
    values = np.array(pixels, np.float32)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(-16.0, 29.0, 0.5, 0.5),
        nodata=-1.0,
    ) as dst:
        dst.write(values, 1)
    return path


def _lonlat(lon: list[float], lat: list[float]) -> Points:
    return Points(np.array(lon), np.array(lat), "EPSG:4326", 0.01)


def test_a_point_takes_the_pixel_it_falls_in(tmp_path: Path) -> None:
    path = _component(tmp_path, "a", [[1, 2], [3, 4]])
    just_inside_the_first = _lonlat([-15.5001, -15.4999], [28.9, 28.4999])
    value, mask = inputs.nearest(path, {"cells": just_inside_the_first})["cells"]
    np.testing.assert_array_equal(value, [1.0, 4.0])
    np.testing.assert_array_equal(mask, [1.0, 1.0])


def test_a_point_outside_the_file_has_no_value(tmp_path: Path) -> None:
    path = _component(tmp_path, "a", [[1, 2], [3, 4]])
    points = _lonlat([-16.2, -14.9, -15.8, -15.8], [28.8, 28.8, 29.3, 27.9])
    value, mask = inputs.nearest(path, {"cells": points})["cells"]
    assert np.isnan(value).all()
    np.testing.assert_array_equal(mask, 0.0)
    mixed = _lonlat([-16.2, -15.8], [28.8, 28.8])
    value, mask = inputs.nearest(path, {"cells": mixed})["cells"]
    np.testing.assert_array_equal(value, [np.nan, 1.0])
    np.testing.assert_array_equal(mask, [0.0, 1.0])


def test_a_component_is_the_pixel_under_the_point_and_nodata_is_none(
    tmp_path: Path,
) -> None:
    files = {
        "shdi": _component(tmp_path, "shdi", [[10, -1]]),
        "imr": _component(tmp_path, "imr", [[30, 40]]),
    }
    points = _lonlat([-15.8, -15.2], [28.8, 28.8])
    found = inputs.deprivation(files, {"cells": points, "lattice": points})
    assert set(found) == {"shdi", "imr"}
    np.testing.assert_array_equal(found["shdi"]["cells"][0], [10.0, np.nan])
    np.testing.assert_array_equal(found["shdi"]["cells"][1], [1.0, 0.0])
    np.testing.assert_array_equal(found["imr"]["lattice"][0], [30.0, 40.0])


#: Two 1 km cells side by side, and the region they make.
TWO_CELLS = Points(
    np.array([[400_500.0, 401_500.0]]), np.array([[3_100_500.0] * 2]), UTM, 1000.0
)
REGION = box(400_000, 3_100_000, 402_000, 3_101_000)


def _water(tmp_path: Path, *polygons: object) -> Path:
    path = tmp_path / "water.gpkg"
    frame = gpd.GeoDataFrame(geometry=list(polygons), crs=UTM).to_crs("EPSG:4326")
    frame.to_file(path, driver="GPKG")
    return path


def test_a_cell_half_under_water_is_half_land(tmp_path: Path) -> None:
    sea = box(399_000, 3_099_000, 400_500, 3_102_000)
    land = inputs.land_share(_water(tmp_path, sea), TWO_CELLS, REGION, REGION)
    np.testing.assert_allclose(land, [[50.0, 100.0]], atol=0.01)


def test_a_cell_that_does_not_touch_the_region_counts_as_all_land(
    tmp_path: Path,
) -> None:
    """Legacy has a land share only for the cells of its index; the others, which the
    lattice borrows from at the region's edge, count as land."""
    sea = box(399_000, 3_099_000, 403_000, 3_102_000)
    west_only = box(400_000, 3_100_000, 400_900, 3_101_000)
    land = inputs.land_share(_water(tmp_path, sea), TWO_CELLS, west_only, west_only)
    np.testing.assert_allclose(land, [[0.0, 100.0]], atol=0.01)


def test_water_that_does_not_touch_the_region_is_not_counted(tmp_path: Path) -> None:
    """A lake under the east cell, when the region is only the west one."""
    lake = box(401_200, 3_100_200, 401_800, 3_100_800)
    west_only = box(400_000, 3_100_000, 401_000, 3_101_000)
    land = inputs.land_share(_water(tmp_path, lake), TWO_CELLS, REGION, west_only)
    np.testing.assert_array_equal(land, [[100.0, 100.0]])
    counted = inputs.land_share(_water(tmp_path, lake), TWO_CELLS, REGION, REGION)
    assert counted[0, 1] == pytest.approx(64.0, abs=0.01)


def test_a_region_with_no_water_is_all_land(tmp_path: Path) -> None:
    far = box(600_000, 3_300_000, 601_000, 3_301_000)
    land = inputs.land_share(_water(tmp_path, far), TWO_CELLS, REGION, REGION)
    np.testing.assert_array_equal(land, [[100.0, 100.0]])


def test_a_lattice_point_takes_its_cells_value_and_the_default_outside() -> None:
    from ghsci.spatial.geo import reproject_coordinates

    lon, lat = reproject_coordinates(
        np.array([400_900.0, 401_100.0, 405_000.0]),
        np.array([3_100_500.0] * 3),
        src_crs=UTM,
        dst_crs="EPSG:4326",
    )
    lattice = Points(np.array(lon), np.array(lat), "EPSG:4326", 0.009)
    found = inputs.on_lattice(np.array([[40.0, 70.0]]), TWO_CELLS, lattice, 100.0)
    np.testing.assert_array_equal(found, [40.0, 70.0, 100.0])


# --- the three rules the first tests would not have caught broken ---------------------


def test_the_last_tile_holds_180_degrees() -> None:
    assert inputs.origin_of(180.0) == (inputs.EE_LCZ_ORIGINS[120], NORTH)


def test_blocks_are_counted_from_earth_engines_north_edge_not_the_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file starts one row north of the origin. From the origin, the point's block
    of two is the file's rows 1 and 2, all zone 6. Counted from the file's top it would
    be rows 0 and 1, and zone 2, the first child, would win the tie."""
    monkeypatch.setattr(inputs, "pyramid_factor", lambda *_: 2)
    pixels = np.full((5, 4), 6)
    pixels[0, :] = 2
    path = tmp_path / "north.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=4,
        height=5,
        count=1,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_origin(WEST, NORTH + PX, PX, PX),
    ) as dst:
        dst.write(pixels.astype(np.uint8), 1)
    value, _ = inputs.zone_rank({"cells": _at(0.5, 0.5)}, 10.0, href=str(path))["cells"]
    assert value[0] == lcz.RANK[6]


def test_a_lattice_point_takes_the_cell_of_its_row_rows_from_the_north() -> None:
    from ghsci.spatial.geo import reproject_coordinates

    cells = Points(
        *np.meshgrid([400_500.0, 401_500.0], [3_101_500.0, 3_100_500.0]), UTM, 1000.0
    )
    values = np.array([[1.0, 2.0], [3.0, 4.0]])  # the first row is the northern one
    lon, lat = reproject_coordinates(
        np.array([400_500.0, 401_500.0, 400_500.0, 401_500.0]),
        np.array([3_101_500.0, 3_101_500.0, 3_100_500.0, 3_100_500.0]),
        src_crs=UTM,
        dst_crs="EPSG:4326",
    )
    lattice = Points(np.array(lon), np.array(lat), "EPSG:4326", 0.009)
    found = inputs.on_lattice(values, cells, lattice, 100.0)
    np.testing.assert_array_equal(found, [1.0, 2.0, 3.0, 4.0])
