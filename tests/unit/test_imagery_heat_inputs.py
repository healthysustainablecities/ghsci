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
from ghsci.imagery.zonal import squares_to_cells
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def unsigned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(planetary, "signed", lambda href: href)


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
