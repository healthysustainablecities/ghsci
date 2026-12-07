"""The urban-heat inputs rule by rule: the hot season, Landsat's two layers, and from a
composite to a project's cells (ADR 0019)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from ghsci.imagery import chelsa, landsat, lcz, planetary
from ghsci.imagery.composite import build_composite
from ghsci.imagery.grid import Grid
from ghsci.imagery.scl import SCL_EXCLUDED
from ghsci.imagery.sentinel2 import index_pass
from ghsci.imagery.zonal import block_means, squares_to_cells
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

GRID_30 = Grid(s2.CRS, s2.WEST, s2.NORTH, 30.0, s2.LANDSAT_SIZE, s2.LANDSAT_SIZE)
GRID_10 = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, s2.SIZE, s2.SIZE)
BOUNDS = s2.utm_box(0, 400).bounds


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
    monkeypatch.setattr(chelsa, "URL", s2.chelsa_months(tmp_path, hottest_first=7))
    monthly = chelsa.monthly_tasmax(box(-2, 10, 3, 14))  # half of it over nodata
    assert chelsa.hottest_start_month(monthly) == 7
    assert monthly[6] == 3100.0 and monthly[0] == 2900.0


def test_chelsa_mean_is_coverage_weighted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with rasterio.open(
        tmp_path / "tasmax.tif",
        "w",
        driver="GTiff",
        width=2,
        height=1,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(0, 1, 1, 1),
        nodata=-32768,
    ) as month:
        month.write(np.array([[3000, 3100]], np.int16), 1)
        month.scales, month.offsets = (0.1,), (-273.15,)
    monkeypatch.setattr(chelsa, "URL", str(tmp_path / "tasmax.tif"))
    # all of the first pixel and a tenth of the second, in the file's units, once
    assert chelsa.monthly_tasmax(box(0, 0, 1.1, 1))[0] == pytest.approx(
        (26.85 + 0.1 * 36.85) / 1.1, abs=1e-3
    )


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


def test_the_landsat_grid_is_on_the_scenes_own_pixels(tmp_path: Path) -> None:
    grid = landsat.covering_grid([s2.landsat_scene(tmp_path)], BOUNDS)
    assert (grid.crs, grid.res) == (s2.CRS, landsat.RES_M)
    assert (grid.west % 30, grid.north % 30) == (s2.WEST % 30, s2.NORTH % 30)
    assert s2.inside_square(grid).sum() >= 13 * 13


def test_a_second_landsat_read_downloads_nothing(tmp_path: Path) -> None:
    scene, blocks = s2.landsat_scene(tmp_path), s2.Blocks()
    grid = landsat.covering_grid([scene], BOUNDS)
    first = landsat.scene_reader(grid, blocks=blocks)(scene)
    for asset in scene["assets"].values():
        s2.blank(asset["href"])
    again = landsat.scene_reader(grid, blocks=blocks)(scene)
    assert first is not None and again is not None
    assert first[0][1].any()
    np.testing.assert_array_equal(first[0][0], again[0][0])
    np.testing.assert_array_equal(first[1][0], again[1][0])


def test_a_cloudy_landsat_block_is_not_downloaded(tmp_path: Path) -> None:
    scene, blocks = s2.landsat_scene(tmp_path, qa=_cloud_but_one()), s2.Blocks()
    landsat.scene_reader(GRID_30, blocks=blocks)(scene)
    # one block a file here: the files are 14 pixels square
    assert len(blocks.kept) == len(scene["assets"])
    cloudy = s2.landsat_scene(
        tmp_path, qa=np.full(_cloud_but_one().shape, 1 << 3, np.uint16)
    )
    seen = s2.Blocks()
    assert landsat.scene_reader(GRID_30, blocks=seen)(cloudy) is None
    assert [key.split("|")[0].endswith("qa_pixel.tif") for key in seen.kept] == [True]


def _cloud_but_one() -> np.ndarray:
    qa = np.full((s2.LANDSAT_SIZE, s2.LANDSAT_SIZE), 1 << 3, np.uint16)
    qa[0, 0] = 0
    return qa


def test_a_landsat_scene_of_the_next_zone_lands_on_the_grid(tmp_path: Path) -> None:
    home = s2.landsat_scene(tmp_path)
    west, north = s2.zone33_corner()
    (tmp_path / "z33").mkdir()
    other = s2.landsat_scene(  # 600 m: zone33_corner leaves 100 m to spare each side
        tmp_path / "z33", west=west, north=north, crs="EPSG:32633", size=20
    )
    grid = landsat.covering_grid([home, home, other], BOUNDS)
    layers = landsat.scene_reader(grid)(other)
    assert layers is not None
    lst, clear = layers[0]
    square = s2.inside_square(grid)  # pixels whose centre is in the 400 m square
    assert grid.crs == s2.CRS and clear[square].all()
    assert lst[square] == pytest.approx(s2.LANDSAT_LST_DN * 0.00341802 + 149.0 - 273.15)


def test_past_a_landsat_scenes_edge_nothing_is_clear(tmp_path: Path) -> None:
    scene = s2.landsat_scene(tmp_path, size=7)  # the north-west 210 m
    layers = landsat.scene_reader(GRID_30)(scene)
    assert layers is not None
    held = np.zeros(GRID_30.shape, bool)
    held[:7, :7] = True
    np.testing.assert_array_equal(layers[0][1], held)
    np.testing.assert_array_equal(layers[1][1], held)


def test_a_landsat_scene_off_the_grid_is_never_opened(tmp_path: Path) -> None:
    scene = s2.landsat_scene(tmp_path, west=s2.WEST + 30_000)
    for asset in scene["assets"].values():
        Path(asset["href"]).unlink()
    assert landsat.scene_reader(GRID_30)(scene) is None


@pytest.mark.parametrize("field", ["proj:transform", "proj:shape", "proj:code"])
def test_a_landsat_scene_without_its_grid_is_named(tmp_path: Path, field: str) -> None:
    scene = s2.landsat_scene(tmp_path)
    del scene["properties"][field]
    with pytest.raises(ValueError, match="LC09_T1"):
        landsat.lattice(scene)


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


def test_a_square_takes_the_class_with_most_coverage(tmp_path: Path) -> None:
    """A lattice at 45° to the map, so a square is a diamond across the map's 5 x 5
    pixels: 60 % of it on the inner ring (zone 2), 40 % on the centre pixel and the
    outer ring (zone 17), which also make up most of its bounding box."""
    from pyproj import Transformer

    crs = "EPSG:32638"  # north is up at 45°E, where EPSG:3995 turns it by 45°
    west, north = 500_000.0, 7_750_000.0
    zones = np.full((5, 5), 17, np.uint8)
    zones[1:4, 1:4] = 2
    zones[2, 2] = 17
    fine = Grid(crs, west, north, 100.0, 5, 5)
    with rasterio.open(tmp_path / "z.tif", "w", **fine.profile(1, "uint8", 0)) as out:
        out.write(zones, 1)
    side = 500 / 2**0.5
    x, y = Transformer.from_crs(crs, "EPSG:3995", always_xy=True).transform(
        west + 250, north - 250
    )
    lattice = Grid("EPSG:3995", x - side / 2, y + side / 2, side, 1, 1)
    assert lcz.heat_rank(tmp_path / "z.tif", lattice)[0, 0] == 16


def test_a_no_zone_square_stays_nan(tmp_path: Path) -> None:
    fine = Grid(s2.CRS, s2.WEST, s2.NORTH, 100.0, 2, 2)
    with rasterio.open(tmp_path / "z.tif", "w", **fine.profile(1, "uint8", 0)) as out:
        out.write(np.zeros((2, 2), np.uint8), 1)
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 100.0, 2, 1)
    assert np.isnan(lcz.heat_rank(tmp_path / "z.tif", lattice)).all()


def test_the_zones_are_clipped_on_the_maps_own_pixels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pixels = Grid("EPSG:4326", 9.0, 45.2, 0.001, 200, 200)
    with rasterio.open(
        tmp_path / "map.tif", "w", **pixels.profile(1, "uint8", None)
    ) as out:
        out.write(np.full(pixels.shape, 2, np.uint8), 1)
    monkeypatch.setattr(lcz, "URL", str(tmp_path / "map.tif"))
    lattice = Grid("EPSG:3035", 4_249_000.0, 2_445_000.0, 1000.0, 3, 3)
    lcz.clip(lattice, tmp_path / "clip.tif")
    with rasterio.open(tmp_path / "clip.tif") as clip:
        assert (clip.crs.to_string(), clip.res) == ("EPSG:4326", (0.001, 0.001))
        assert clip.nodata == 0
        assert ((clip.bounds.left - 9.0) / 0.001) % 1 == pytest.approx(0, abs=1e-6)
    assert lcz.heat_rank(tmp_path / "clip.tif", lattice).tolist() == [[16.0] * 3] * 3


def test_a_cell_spanning_squares_takes_the_rank_covering_most_of_it() -> None:
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 100.0, 4, 4)
    ranks = np.tile([16.0, 1.0, 16.0, 1.0], (4, 1))
    # 80, 100 and 80 m of it, so its centre is on rank 1
    assert lcz.cell_rank(ranks, lattice, [s2.utm_box(20, 280)]) == [16]


@pytest.mark.parametrize("column", [1, 2])
def test_a_cell_on_a_square_with_no_rank_has_none(column: int) -> None:
    """Stored in EPSG:4326, the cell comes back overlapping its neighbours by rounding
    error, which must not hand it their rank; a real overlap does."""
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 100.0, 4, 4)
    ranks = np.tile([16.0, 1.0, 16.0, 1.0], (4, 1))
    ranks[:, column] = np.nan
    west = 100.0 * column
    assert np.isnan(lcz.cell_rank(ranks, lattice, [s2.utm_box(west, west + 100)])).all()
    assert np.isfinite(
        lcz.cell_rank(ranks, lattice, [s2.utm_box(west - 30, west + 100)])
    ).all()


@pytest.mark.parametrize("res", [1000.0, 100.0])
def test_a_round_trip_through_epsg_4326_hands_no_cell_a_rank(res: float) -> None:
    """EPSG:5635 moves a vertex 1.3 mm there and back, the most of the CRSs measured:
    over 1e-6 of a 1 km square, and ten times that of a 100 m one."""
    lattice = Grid("EPSG:5635", 1_816_000.0, 982_000.0, res, 5, 5)  # Las Palmas
    ranks = np.full(lattice.shape, 16.0)
    ranks[1:4, 1:4] = np.nan
    cells = list(gpd.GeoSeries(lattice.squares(), crs=lattice.crs).to_crs(4326))
    found = lcz.cell_rank(ranks, lattice, cells).reshape(lattice.shape)
    np.testing.assert_array_equal(found, ranks)


@pytest.mark.parametrize("pair", [(3, 8), (8, 3)])
def test_a_tie_goes_to_the_higher_zone(tmp_path: Path, pair: tuple[int, int]) -> None:
    fine = Grid(s2.CRS, s2.WEST, s2.NORTH, 100.0, 2, 1)
    with rasterio.open(tmp_path / "z.tif", "w", **fine.profile(1, "uint8", 0)) as out:
        out.write(np.array([pair], np.uint8), 1)
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 200.0, 1, 1)
    assert lcz.heat_rank(tmp_path / "z.tif", lattice)[0, 0] == 13  # zone 8


@pytest.mark.parametrize("ranks", [[1.0, 16.0], [16.0, 1.0]])
def test_a_cell_on_a_tie_takes_the_higher_rank(ranks: list[float]) -> None:
    lattice = Grid("EPSG:4326", 9.0, 46.0, 0.1, 2, 1)
    cell = box(9.0, 45.9, 9.2, 46.0)
    assert lcz.cell_rank(np.array([ranks]), lattice, [cell]) == [16]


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


def test_the_season_is_one_function() -> None:
    today = date(2026, 1, 1)
    # the months the project fixes
    assert chelsa.hot_season(6, None, 2025, today) == ("2025-06-01", "2025-10-01", 6)
    # the climate's, whatever the project's start month says
    austral = [25.0, 24, 18, 14, 10, 8, 7, 8, 10, 14, 20, 24]
    assert chelsa.hot_season(6, austral, 2025, today) == (
        "2024-11-01",
        "2025-03-01",
        11,
    )


def _counted(monkeypatch: pytest.MonkeyPatch, means: list[float]) -> list[object]:
    """``chelsa.monthly_tasmax`` replaced by ``means``; the regions it was asked for."""
    asked: list[object] = []
    monkeypatch.setattr(
        chelsa, "monthly_tasmax", lambda region: asked.append(region) or list(means)
    )
    return asked


def _kept(tmp_path: Path, region: object, **more: object) -> list[float]:
    store: dict[str, object] = {
        "cache_dir": tmp_path / "climate",
        "catalog_path": tmp_path / "catalog.sqlite",
        "cache_enabled": True,
    }
    return chelsa.kept_monthly_tasmax(region, **(store | more))  # type: ignore[arg-type]


def test_kept_means_are_read_once_per_region(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    means = [float(m) for m in range(12)]
    asked = _counted(monkeypatch, means)
    region = box(0, 0, 1, 1)
    assert _kept(tmp_path, region) == means
    assert _kept(tmp_path, region) == means
    assert len(asked) == 1
    # another region is another entry
    _kept(tmp_path, box(0, 0, 2, 1))
    assert len(asked) == 2


def test_without_a_store_or_with_the_cache_off_the_means_are_read_every_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _counted(monkeypatch, [1.0] * 12)
    region = box(0, 0, 1, 1)
    for _ in range(2):
        _kept(tmp_path, region, cache_dir=None, catalog_path=None)
    assert len(asked) == 2
    for _ in range(2):
        _kept(tmp_path, region, cache_enabled=False)
    assert len(asked) == 4
    # and nothing is written to the shared store with the cache off
    assert not (tmp_path / "climate").exists()


@pytest.mark.parametrize("damaged", ["[1.0, NaN]", "[1.0]", "not json"])
def test_a_damaged_kept_file_is_read_again_from_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damaged: str
) -> None:
    """Without a catalog nothing else would notice it, and no update mode reads the
    climate again: the file would stop the layers for good."""
    asked = _counted(monkeypatch, [1.0] * 12)
    region = box(0, 0, 1, 1)
    _kept(tmp_path, region, catalog_path=None)
    (kept,) = (tmp_path / "climate").rglob("tasmax.json")
    kept.write_text(damaged)
    assert _kept(tmp_path, region, catalog_path=None) == [1.0] * 12
    assert len(asked) == 2
    assert _kept(tmp_path, region, catalog_path=None) == [1.0] * 12
    assert len(asked) == 2
