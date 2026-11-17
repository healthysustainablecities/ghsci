"""The urban-heat inputs rule by rule: the hot season, Landsat's two layers, and from a
composite to a project's cells (ADR 0019)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio

from ghsci.imagery import chelsa, landsat, lcz, planetary
from ghsci.imagery.composite import SCL_EXCLUDED, build_composite
from ghsci.imagery.read import Grid
from ghsci.imagery.sentinel2 import index_pass
from ghsci.imagery.zonal import block_means, squares_to_cells
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

GRID_30 = Grid(s2.CRS, s2.WEST, s2.NORTH, 30.0, s2.LANDSAT_SIZE, s2.LANDSAT_SIZE)
GRID_10 = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, s2.SIZE, s2.SIZE)


@pytest.fixture(autouse=True)
def unsigned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(planetary, "signed", lambda href: href)


def test_the_hottest_four_months_are_those_of_the_climate() -> None:
    north = [5.0, 6, 9, 12, 16, 19, 25, 27, 26, 24, 10, 6]
    assert chelsa.hottest_start_month(north) == 7
    # the austral summer runs through the new year
    south = [25.0, 24, 18, 14, 10, 8, 7, 8, 10, 14, 20, 24]
    assert chelsa.hottest_start_month(south) == 11


def test_the_climate_is_read_over_the_region_land_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from shapely.geometry import box

    monkeypatch.setattr(chelsa, "URL", s2.chelsa_months(tmp_path, hottest_first=7))
    monthly = chelsa.monthly_tasmax(box(-2, 10, 3, 14))  # half of it over nodata
    assert chelsa.hottest_start_month(monthly) == 7
    assert monthly[6] == 3100.0 and monthly[0] == 2900.0


@pytest.mark.parametrize(
    ("start_month", "year", "today", "window"),
    [
        (7, 2025, date(2026, 1, 1), (date(2025, 7, 1), date(2025, 11, 1))),
        # ended on the day: a complete season
        (6, 2026, date(2026, 10, 1), (date(2026, 6, 1), date(2026, 10, 1))),
        # under way, so last year's
        (7, 2026, date(2026, 10, 15), (date(2025, 7, 1), date(2025, 11, 1))),
        # runs into the next year
        (11, 2024, date(2026, 1, 1), (date(2024, 11, 1), date(2025, 3, 1))),
        (11, 2025, date(2026, 1, 1), (date(2024, 11, 1), date(2025, 3, 1))),
        (9, 2024, date(2026, 1, 1), (date(2024, 9, 1), date(2025, 1, 1))),
    ],
)
def test_the_season_is_the_last_that_has_ended(
    start_month: int, year: int, today: date, window: tuple[date, date]
) -> None:
    assert chelsa.season_window(start_month, year, today) == window


def test_landsat_temperature_and_albedo_on_clear_land(tmp_path: Path) -> None:
    item = s2.landsat_scene(tmp_path)
    layers = landsat.scene_reader(GRID_30)(item)
    assert layers is not None
    (lst, clear), (albedo, same) = layers
    assert clear.all() and same.all()
    np.testing.assert_allclose(
        lst, s2.LANDSAT_LST_DN * 0.00341802 + 149.0 - 273.15, rtol=1e-9
    )
    reflectance = s2.LANDSAT_SR_DN * 2.75e-05 - 0.2
    # the weights add to 1.016, the normaliser
    np.testing.assert_allclose(
        albedo, (1.016 * reflectance - 0.0018) / 1.016, rtol=1e-9
    )


@pytest.mark.parametrize(
    ("qa", "radsat", "thermal"),
    [
        (1, 0, s2.LANDSAT_LST_DN),  # fill
        (1 << 1, 0, s2.LANDSAT_LST_DN),  # dilated cloud
        (1 << 2, 0, s2.LANDSAT_LST_DN),  # cirrus
        (1 << 3, 0, s2.LANDSAT_LST_DN),  # cloud
        (1 << 4, 0, s2.LANDSAT_LST_DN),  # cloud shadow
        (1 << 7, 0, s2.LANDSAT_LST_DN),  # water
        (0, 1, s2.LANDSAT_LST_DN),  # a saturated band
        (0, 0, 0),  # no thermal value
    ],
)
def test_a_landsat_pixel_counts_only_when_clear(
    tmp_path: Path, qa: int, radsat: int, thermal: int
) -> None:
    shape = (s2.LANDSAT_SIZE, s2.LANDSAT_SIZE)
    item = s2.landsat_scene(
        tmp_path,
        qa=np.full(shape, 0, np.uint16) | (np.eye(*shape, dtype=np.uint16) * qa),
        radsat=np.eye(*shape, dtype=np.uint16) * radsat,
        thermal=np.where(np.eye(*shape, dtype=bool), thermal, s2.LANDSAT_LST_DN),
    )
    layers = landsat.scene_reader(GRID_30)(item)
    assert layers is not None
    np.testing.assert_array_equal(layers[0][1], ~np.eye(*shape, dtype=bool))


def test_a_landsat_scene_with_no_clear_pixel_reads_no_band(tmp_path: Path) -> None:
    item = s2.landsat_scene(
        tmp_path, qa=np.full((s2.LANDSAT_SIZE, s2.LANDSAT_SIZE), 1 << 3, np.uint16)
    )
    del item["assets"]["lwir11"]
    assert landsat.scene_reader(GRID_30)(item) is None


def test_only_tier_1_surface_temperature_scenes_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    keep = s2.landsat_scene(tmp_path)
    tier_2 = s2.landsat_scene(tmp_path, category="T2")
    surface_reflectance_only = s2.landsat_scene(tmp_path)
    surface_reflectance_only["properties"]["landsat:correction"] = "L2SR"
    bodies: list[dict] = []
    monkeypatch.setattr(
        httpx,
        "post",
        s2.fake_search([tier_2, keep, surface_reflectance_only], bodies),
    )
    assert landsat.search((1.0, 2.0, 3.0, 4.0), "2025-07-01", "2025-11-01") == [keep]
    assert bodies[0]["collections"] == ["landsat-c2-l2"]
    assert bodies[0]["query"] == {"platform": {"in": ["landsat-8", "landsat-9"]}}
    assert bodies[0]["datetime"] == "2025-07-01T00:00:00Z/2025-11-01T00:00:00Z"


def test_a_token_is_asked_for_once_per_storage_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    monkeypatch.undo()
    urls: list[str] = []

    def get(url: str, *, timeout: float) -> httpx.Response:
        urls.append(url)
        return httpx.Response(
            200, json={"token": "se=1&sig=x"}, request=httpx.Request("GET", url)
        )

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(planetary, "_tokens", {})
    href = "https://landsateuwest.blob.core.windows.net/landsat-c2/level-2/a.TIF"
    assert planetary.signed(href) == f"{href}?se=1&sig=x"
    planetary.signed(href.replace("a.TIF", "b.TIF"))
    assert urls == [f"{planetary._SAS_URL}/landsateuwest/landsat-c2"]


def test_two_indices_share_a_scenes_mask_and_water_can_be_masked(
    tmp_path: Path,
) -> None:
    items = {item["id"]: item for item in s2.scenes(tmp_path)}
    both = [("nir", "red"), ("swir16", "nir")]
    layers = index_pass(GRID_10, both)([items["S2A_a"]])
    assert layers is not None
    (ndvi, usable), (ndbi, same) = layers
    assert usable.all() and same.all()
    np.testing.assert_allclose(ndvi[:, 0], 2 / 3, rtol=1e-3)
    np.testing.assert_allclose(ndbi[:, 0], -1 / 4, rtol=1e-3)
    # scene A's class 4 masked as if it were water: nothing is left
    assert index_pass(GRID_10, both, SCL_EXCLUDED | {4})([items["S2A_a"]]) is None


def test_a_composite_counts_each_layer_alone(tmp_path: Path) -> None:
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 2, 1)

    def scene(item: dict) -> list:
        values = np.array([[item["v"], item["v"]]], float)
        return [
            (values, np.array([[True, False]])),
            (values * 2, np.array([[True, True]])),
        ]

    out = tmp_path / "c.tif"
    used = build_composite([{"v": 1}, {"v": 3}], grid, scene, out, layers=2)
    assert used == 2
    with rasterio.open(out) as src:
        bands = src.read()
    np.testing.assert_allclose(bands[0], [[2, np.nan]])  # first layer's mean
    np.testing.assert_allclose(bands[1], [[4, 4]])  # second layer's
    np.testing.assert_allclose(bands[2], [[2, 0]])  # counts
    np.testing.assert_allclose(bands[3], [[2, 2]])


def test_a_block_averages_its_valid_pixels(tmp_path: Path) -> None:
    fine = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 4, 2)
    values = np.array([[1, 3, 10, 10], [np.nan, 5, 20, np.nan]], np.float32)
    path = tmp_path / "c.tif"
    with rasterio.open(path, "w", **fine.profile(2, "float32", np.nan)) as dst:
        dst.write(np.stack([values, values * 0]))
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 20.0, 2, 1)
    [block] = block_means(path, 1, lattice)
    np.testing.assert_allclose(block, [[3, 40 / 3]], rtol=1e-6)


def test_a_one_band_file_averages_over_the_lattice_too(tmp_path: Path) -> None:
    fine = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, 2, 1)
    with rasterio.open(
        tmp_path / "c.tif", "w", **fine.profile(1, "float32", np.nan)
    ) as dst:
        dst.write(np.array([[1, 3]], np.float32), 1)
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 20.0, 1, 1)
    [block] = block_means(tmp_path / "c.tif", 1, lattice)
    assert block[0, 0] == pytest.approx(2.0)


def test_a_square_takes_its_commonest_zone_and_the_rank_of_that_zone(
    tmp_path: Path,
) -> None:
    fine = Grid(s2.CRS, s2.WEST, s2.NORTH, 100.0, 4, 4)
    zones = np.zeros((4, 4), np.uint8)
    zones[:2, :2] = [[2, 2], [2, 17]]  # 2 is the commonest, though 17 is present
    zones[2:, :2] = [[15, 0], [0, 0]]  # a zone with no data beside it still counts
    zones[:2, 2:] = 17
    with rasterio.open(tmp_path / "z.tif", "w", **fine.profile(1, "uint8", 0)) as out:
        out.write(zones, 1)
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 200.0, 2, 2)
    ranks = lcz.heat_rank(tmp_path / "z.tif", lattice)
    assert ranks[0, 0] == 16
    assert ranks[1, 0] == 17
    assert ranks[0, 1] == 1
    assert np.isnan(ranks[1, 1])


def test_squares_run_row_by_row_from_the_top_left() -> None:
    grid = Grid(s2.CRS, 0.0, 300.0, 100.0, 2, 3)
    squares = grid.squares()
    assert [square.bounds for square in squares[:3]] == [
        (0, 200, 100, 300),
        (100, 200, 200, 300),
        (0, 100, 100, 200),
    ]
    assert len(squares) == grid.width * grid.height


def test_a_cell_takes_the_coverage_weighted_mean_of_the_squares_it_touches() -> None:
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 200.0, 2, 2)
    # the south is sea in the first band
    bands = np.array([[[1, 3], [np.nan, np.nan]], [[0, 0], [0, 0]]], np.float32)
    across = s2.utm_box(100, 300)  # half a square each way
    means = squares_to_cells(bands, lattice, [across])
    assert means.shape == (1, 2)
    assert means[0, 0] == pytest.approx(2.0, abs=1e-3)


@pytest.mark.parametrize("res", [1000.0, 100.0])
def test_a_cell_on_a_square_with_no_value_keeps_none(res: float) -> None:
    """A mean divides by the coverage with a value, so a sliver of a neighbour would be
    the whole of it; and a sliver dropped must not move a cell that has one."""
    lattice = Grid("EPSG:5635", 1_816_000.0, 982_000.0, res, 5, 5)  # Las Palmas
    values = np.arange(25.0, dtype=np.float32).reshape(lattice.shape)
    values[1:4, 1:4] = np.nan
    cells = list(gpd.GeoSeries(lattice.squares(), crs=lattice.crs).to_crs(4326))
    found = squares_to_cells(values[np.newaxis], lattice, cells)
    np.testing.assert_allclose(
        found[:, 0].reshape(lattice.shape), values, rtol=0, atol=1e-6
    )
