"""The urban-heat inputs rule by rule: the hot season, Landsat's two layers, and from a
composite to a project's cells (ADR 0019)."""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio

from ghsci.imagery import landsat, planetary
from ghsci.imagery.composite import build_composite
from ghsci.imagery.grid import Grid
from ghsci.imagery.scl import SCL_EXCLUDED
from ghsci.imagery.sentinel2 import index_pass
from ghsci.imagery.zonal import squares_to_cells
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

GRID_30 = Grid(s2.CRS, s2.WEST, s2.NORTH, 30.0, s2.LANDSAT_SIZE, s2.LANDSAT_SIZE)
GRID_10 = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, s2.SIZE, s2.SIZE)
BOUNDS = s2.utm_box(0, 400).bounds


@pytest.fixture(autouse=True)
def unsigned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(planetary, "signed", lambda href: href)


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
