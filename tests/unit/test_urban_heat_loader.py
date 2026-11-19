"""UrbanHeatLoader on synthetic scenes served by a fake STAC API, and in the plan."""

from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from typing import Any

import geopandas as gpd
import httpx
import numpy as np
import pytest
import rasterio
from pydantic import ValidationError
from rasterio.warp import transform_bounds
from shapely.geometry import box

from ghsci._hashing import canonical_digest
from ghsci.imagery import chelsa, lcz, planetary, sentinel2
from ghsci.imagery.read import Grid
from ghsci.loaders._download import DownloadHTTPError
from ghsci.loaders.builtins import _age_structure, _grdi, _population_countries
from ghsci.loaders.builtins.urban_heat import (
    RECIPE_VERSION,
    UrbanHeatLoader,
    _block_mean,
    _density,
    _land,
    _land_means,
)
from ghsci.loaders.types import CuratedWriteBatch
from ghsci.orchestration.resolver.apply_resolution import (
    loader_settings_identities,
    planned_loader_classes,
)
from ghsci.settings.draft import project_config_from_stored_json
from ghsci.settings.project_config import CRSReference, ProjectConfig
from ghsci.settings.urban_heat import UrbanHeatConfig
from ghsci.testing import make_project_config
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit

FIXED = {"season": "fixed", "season_start_month": 6, "scale_m": 200.0}


class _Observation:
    def __init__(self, feature_id: Any, value: float) -> None:
        self.feature_id, self.attribute_key = feature_id, "population_total"
        self.value_numeric = value


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    scenes = {
        "sentinel-2-c1-l2a": s2.scenes(tmp_path),
        "landsat-c2-l2": [s2.landsat_scene(tmp_path)],
    }
    bodies: list[dict] = []
    monkeypatch.setattr(httpx, "post", s2.fake_search([], bodies, scenes))
    monkeypatch.setattr(planetary, "signed", lambda href: href)
    urls = s2.static_layers(tmp_path, monkeypatch)
    region = s2.feature("region", "project_region", s2.utm_box(0, 400))
    west = s2.feature("grid_cell", "px_0_0", s2.utm_box(0, 200))
    east = s2.feature("grid_cell", "px_0_1", s2.utm_box(200, 400))
    raster_grid = s2.upstream("raster_grid", [west, east])
    raster_grid.applied["observations"] = [_Observation(west.id, 80.0)]  # type: ignore[index]
    return {
        "scenes": scenes,
        "bodies": bodies,
        "urls": urls,
        "upstreams": {
            "region": s2.upstream("region", [region]),
            "raster_grid": raster_grid,
        },
        "region": region.id,
        "west": west.id,
        "east": east.id,
    }


def _values(batch: CuratedWriteBatch) -> dict[tuple[Any, str], Any]:
    return {
        (o.feature_id, o.attribute_key): (
            o.value_numeric if o.value_type == "numeric" else o.value_text
        )
        for o in batch.observations
    }


def test_the_inputs_reach_the_cells_and_the_season_the_region(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    v, region, west, east = (
        _values(batch),
        setup["region"],
        setup["west"],
        setup["east"],
    )
    lst = s2.LANDSAT_LST_DN * 0.00341802 + 149.0 - 273.15
    assert v[west, "lst_c"] == v[east, "lst_c"] == pytest.approx(lst, abs=1e-3)
    assert v[west, "albedo"] == pytest.approx(0.198, abs=0.001)
    assert v[west, "ndvi_hot"] == pytest.approx(2 / 3, abs=1e-3)
    assert v[east, "ndvi_hot"] == pytest.approx(1 / 6, abs=1e-3)
    assert v[west, "ndbi"] == pytest.approx(-1 / 4, abs=1e-3)
    assert v[east, "ndbi"] == pytest.approx(1 / 10, abs=1e-3)
    # 80 people over 0.08 km², and none in the east
    assert v[west, "pop_density"] == pytest.approx(1000.0, abs=1)
    assert v[east, "pop_density"] == pytest.approx(0.0, abs=1e-6)
    # compact midrise keeps much heat, water the least
    assert v[west, "lcz_rank"] == 16
    assert v[east, "lcz_rank"] == 1
    assert v[west, "heat_land_share"] > 0.9
    # 40 of 100 people are under 5 or 65 and over, 30 children per 40 of working age
    assert v[west, "popv_pct"] == pytest.approx(40.0)
    assert v[west, "cdr"] == pytest.approx(75.0)
    assert v[east, "popv_pct"] is None
    assert v[east, "cdr"] is None
    assert v[region, "hot_season_start"] == "2025-06-01"
    assert v[region, "hot_season_end"] == "2025-10-01"
    assert len(batch.observations) == 2 + 2 * 9
    assert batch.retired_observation_scopes == [
        ("grid_cell", "shdi"),
        ("grid_cell", "imr"),
    ]

    details = batch.details_json
    assert details["hot_season"] == ["2025-06-01", "2025-10-01"]
    assert details["landsat_scene_ids"] == ["LC09_T1"]
    assert details["sentinel2_scene_ids"] == ["S2A_a", "S2B_b"]
    assert details["sentinel2_scenes_with_clear_pixels"] == 2
    # a reused run never opens them: declared, they survive the run's pruning
    assert {
        member.member_name
        for artifact in batch.required_artifacts
        for member in artifact.members
    } >= {"landsat.tif", "sentinel2.tif"}
    assert details["metric_crs"] == s2.CRS
    assert details["lcz_version"] == "v3.0.0"
    assert details["worldpop"] == {
        "release": "R2025A",
        "year": 2025,
        "countries": ["ITA"],
        "countries_without_product": [],
    }
    assert {b["collections"][0] for b in setup["bodies"]} == set(setup["scenes"])
    assert all(
        b["datetime"] == "2025-06-01T00:00:00Z/2025-10-01T00:00:00Z"
        for b in setup["bodies"]
    )


def test_each_composite_sits_on_its_scenes_own_pixels(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    context = s2.context(tmp_path, metric_crs="EPSG:3035", **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    found = {
        member.member_name: Path(artifact.root_path) / member.member_name
        for artifact in batch.required_artifacts
        for member in artifact.members
    }
    with rasterio.open(found["sentinel2.tif"]) as src:
        assert (src.crs.to_string(), src.res) == (s2.CRS, (40.0, 40.0))
        assert (src.transform.c % 40, src.transform.f % 40) == (0, 0)
    with rasterio.open(found["landsat.tif"]) as src:
        assert (src.crs.to_string(), src.res) == (s2.CRS, (30.0, 30.0))
        assert (src.transform.c % 30, src.transform.f % 30) == (s2.WEST % 30, 0)
    assert batch.details_json["sentinel2_resolution_m"] == 40.0
    # the squares keep the CRS asked for
    assert batch.details_json["metric_crs"] == "EPSG:3035"


def test_a_landsat_scene_of_the_next_zone_reaches_the_cells(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """The season's only Landsat scene is in the next UTM zone: its composite is there,
    Sentinel-2's is not, and the land mask and the squares cross between them."""
    west, north = s2.zone33_corner()
    (tmp_path / "z33").mkdir()
    setup["scenes"]["landsat-c2-l2"][:] = [
        s2.landsat_scene(
            tmp_path / "z33", west=west, north=north, crs="EPSG:32633", size=20
        )
    ]
    batch = UrbanHeatLoader().derive(s2.context(tmp_path, **FIXED), setup["upstreams"])
    found = {
        member.member_name: Path(artifact.root_path) / member.member_name
        for artifact in batch.required_artifacts
        for member in artifact.members
    }
    with rasterio.open(found["landsat.tif"]) as src:
        assert src.crs.to_string() == "EPSG:32633"
    with rasterio.open(found["sentinel2.tif"]) as src:
        assert src.crs.to_string() == s2.CRS
    v = _values(batch)
    lst = s2.LANDSAT_LST_DN * 0.00341802 + 149.0 - 273.15
    for cell in (setup["west"], setup["east"]):
        assert v[cell, "lst_c"] == pytest.approx(lst, abs=1e-3)
        assert v[cell, "albedo"] == pytest.approx(0.198, abs=0.001)


def test_water_is_masked_in_the_season_as_cloud_is(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """Scene B sees the east as water: the east keeps scene A's reading alone, 0, where
    the two scenes' mean would be 1/6."""
    west = np.zeros((s2.SIZE, s2.SIZE), bool)
    west[:, : s2.SIZE // 2] = True
    full = np.full((s2.SIZE, s2.SIZE), 1.0)
    (tmp_path / "wet").mkdir()
    wet = s2._item(
        tmp_path / "wet",
        "S2B_b",
        np.where(west, 9, 6),
        0.4 * full,
        0.2 * full,
        0.4 * full,
    )
    scenes = setup["scenes"]["sentinel-2-c1-l2a"]
    scenes[:] = [wet, *(scene for scene in scenes if scene["id"] == "S2A_a")]
    batch = UrbanHeatLoader().derive(s2.context(tmp_path, **FIXED), setup["upstreams"])
    v = _values(batch)
    assert v[setup["east"], "ndvi_hot"] == pytest.approx(0.0, abs=1e-3)
    assert v[setup["west"], "ndvi_hot"] == pytest.approx(2 / 3, abs=1e-3)


def _one_store(monkeypatch: pytest.MonkeyPatch) -> s2.Blocks:
    """One block store for every run of a test, to look into."""
    kept = s2.Blocks()
    monkeypatch.setattr("ghsci.imagery.read.block_store", lambda ctx: nullcontext(kept))
    return kept


def _blank_every_file(scenes: dict[str, list[dict[str, Any]]]) -> None:
    """Were a file downloaded again, it would hold nothing."""
    for items in scenes.values():
        for item in items:
            for asset in item["assets"].values():
                s2.blank(asset["href"])


def test_heat_finds_the_blocks_green_kept(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = _one_store(monkeypatch)
    items = setup["scenes"]["sentinel-2-c1-l2a"]
    grid = sentinel2.covering_grid(items, s2.utm_box(0, 400).bounds, 40.0)
    green = sentinel2.index_pass_on_tiles(grid, [("nir", "red")], blocks=kept)
    for one in sentinel2.passes(items):
        green(one)
    before = set(kept.kept)
    UrbanHeatLoader().derive(s2.context(tmp_path, **FIXED), setup["upstreams"])
    files = {Path(key.split("|")[0]).name for key in set(kept.kept) - before}
    new = {name.split("_")[-1] for name in files if name.startswith("S2")}
    assert new == {"swir16.tif"}  # no red, near-infrared or classification block


def test_a_second_project_and_a_repair_download_no_image_block(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = _one_store(monkeypatch)
    loader, upstreams = UrbanHeatLoader(), setup["upstreams"]
    first = loader.derive(s2.context(tmp_path / "a", **FIXED), upstreams)
    count = len(kept.kept)
    _blank_every_file(setup["scenes"])
    other = loader.derive(s2.context(tmp_path / "b", **FIXED), upstreams)
    repair = loader.derive(
        s2.context(tmp_path / "a", **FIXED).model_copy(update={"force_refresh": True}),
        upstreams,
    )
    assert len(kept.kept) == count  # Landsat's blocks included
    assert any("T1_lwir11.tif" in key for key in kept.kept)
    assert other.details_json["sentinel2_composite_cache"] == "built"
    assert repair.details_json["landsat_composite_cache"] == "forced"
    assert _values(other) == _values(repair) == _values(first)


def test_with_no_store_the_values_are_the_same(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = _one_store(monkeypatch)
    loader, upstreams = UrbanHeatLoader(), setup["upstreams"]
    stored = loader.derive(s2.context(tmp_path / "a", **FIXED), upstreams)
    monkeypatch.setattr("ghsci.imagery.read.block_store", lambda ctx: nullcontext(None))
    plain = loader.derive(s2.context(tmp_path / "b", **FIXED), upstreams)
    assert kept.kept and _values(plain) == _values(stored)


def test_a_season_across_new_year_builds_from_an_empty_store(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    for item in setup["scenes"]["sentinel-2-c1-l2a"]:
        item["properties"]["datetime"] = "2025-01-05T10:00:00Z"
    context = s2.context(
        tmp_path,
        cache_dir=tmp_path / "cache",  # a real store, with nothing of green's year
        **FIXED | {"season_start_month": 11, "year": 2024},
    )
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    assert batch.details_json["hot_season"] == ["2024-11-01", "2025-03-01"]
    assert _values(batch)[setup["west"], "ndvi_hot"] == pytest.approx(2 / 3, abs=1e-3)
    assert (tmp_path / "cache" / "imagery" / "blocks.sqlite").exists()


def test_a_band_with_no_average_copy_fails_naming_the_file(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    red = setup["scenes"]["sentinel-2-c1-l2a"][0]["assets"]["red"]["href"]
    with rasterio.open(red, "r+") as dst:
        dst.update_tags(OVR_RESAMPLING_ALG="NEAREST")
    with pytest.raises(ValueError, match=r"red\.tif.*not declared average"):
        UrbanHeatLoader().derive(s2.context(tmp_path, **FIXED), setup["upstreams"])


def test_the_composites_are_reused_until_a_scene_list_changes(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    def run() -> CuratedWriteBatch:
        context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
        return UrbanHeatLoader().derive(context, setup["upstreams"])

    first, again = run(), run()
    assert again.details_json["landsat_composite_cache"] == "hit"
    assert again.details_json["sentinel2_composite_cache"] == "hit"
    assert again.details_json["lcz_cache"] == "hit"
    assert len(setup["urls"]) == 20
    assert _values(again) == _values(first)
    setup["scenes"]["sentinel-2-c1-l2a"].pop()
    changed = run()
    assert changed.details_json["landsat_composite_cache"] == "hit"
    assert changed.details_json["sentinel2_composite_cache"] == "built"


def test_a_sensor_with_no_scene_writes_none_of_its_keys(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    setup["scenes"]["landsat-c2-l2"].clear()
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    written = {o.attribute_key for o in batch.observations}
    assert written == {
        "ndvi_hot",
        "ndbi",
        "pop_density",
        "heat_land_share",
        "lcz_rank",
        "popv_pct",
        "cdr",
        "hot_season_start",
        "hot_season_end",
    }
    assert batch.details_json["keys_written"] == [
        "ndvi_hot",
        "ndbi",
        "pop_density",
        "heat_land_share",
        "lcz_rank",
        "popv_pct",
        "cdr",
    ]
    retired = {key for _, key in batch.retired_observation_scopes}
    assert {"lst_c", "albedo"} <= retired


def test_a_gap_in_landsat_is_still_land(tmp_path: Path, setup: dict[str, Any]) -> None:
    thermal = np.full((s2.LANDSAT_SIZE, s2.LANDSAT_SIZE), s2.LANDSAT_LST_DN, np.uint16)
    thermal[:, : s2.LANDSAT_SIZE // 2] = 0  # fill, as over land with no emissivity
    setup["scenes"]["landsat-c2-l2"][:] = [s2.landsat_scene(tmp_path, thermal=thermal)]
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    v = _values(batch)
    assert v[setup["west"], "lst_c"] is None
    assert v[setup["west"], "heat_land_share"] > 0.9


def test_a_cell_on_a_square_with_no_value_has_none(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    thermal = np.full((s2.LANDSAT_SIZE, s2.LANDSAT_SIZE), s2.LANDSAT_LST_DN, np.uint16)
    thermal[:, : s2.LANDSAT_SIZE // 2] = 0  # no temperature west of 210 m
    setup["scenes"]["landsat-c2-l2"][:] = [s2.landsat_scene(tmp_path, thermal=thermal)]

    def cell(west: float, east: float) -> Any:
        utm = box(s2.WEST + west, s2.NORTH - 200, s2.WEST + east, s2.NORTH - 100)
        wgs84 = gpd.GeoSeries([utm], crs=s2.CRS).to_crs(4326).iloc[0]
        return s2.feature("grid_cell", str(west), wgs84)

    # 1 mm over the edge of the square to its east, as a cell stored in EPSG:4326 can be
    without, valued = cell(100, 200.001), cell(300, 400)
    setup["upstreams"]["raster_grid"] = s2.upstream("raster_grid", [without, valued])
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED | {"scale_m": 100.0})
    v = _values(UrbanHeatLoader().derive(context, setup["upstreams"]))
    assert v[without.id, "lst_c"] is None
    lst = s2.LANDSAT_LST_DN * 0.00341802 + 149.0 - 273.15
    assert v[valued.id, "lst_c"] == pytest.approx(lst, abs=1e-3)


def test_a_square_takes_its_pixels_by_the_share_of_each_in_it(tmp_path: Path) -> None:
    """A square in another CRS than the pixels, turned 45° to them: a diamond with
    about half its area on the 2 x 2 pixels in the middle and half on the 100s around
    them. Its value is the pixels' mean by the area of each inside it, to within a
    thousandth: a warp's average of the same pixels is 0.2 off."""
    from pyproj import Transformer

    crs = "EPSG:32638"  # north is up at 45°E, where EPSG:3995 turns it by 45°
    west, north = 500_000.0, 7_750_000.0
    pixels = np.full((6, 6), 100.0, np.float32)
    pixels[2:4, 2:4] = [[1.0, 2.0], [3.0, 4.0]]
    fine = Grid(crs, west, north, 100.0, 6, 6)
    profile = fine.profile(1, "float32", np.nan)
    side = 400 / 2**0.5  # its corners reach 200 m from the middle, along the pixels
    x, y = Transformer.from_crs(crs, "EPSG:3995", always_xy=True).transform(
        west + 300, north - 300
    )
    lattice = Grid("EPSG:3995", x - side / 2, y + side / 2, side, 1, 1)
    [diamond] = gpd.GeoSeries(lattice.squares(), crs=lattice.crs).to_crs(crs)
    inside = np.array([diamond.intersection(pixel).area for pixel in fine.squares()])
    by_area = float((inside * pixels.ravel()).sum() / inside.sum())
    assert 45 < by_area < 55
    assert _block_mean(pixels, profile, lattice)[0, 0] == pytest.approx(
        by_area, abs=1e-3
    )


def _composite(path: Path, layer: np.ndarray, readings: np.ndarray) -> Path:
    bands = np.stack([layer, layer, readings, readings]).astype(np.float32)
    grid = Grid(s2.CRS, s2.WEST, s2.NORTH, 10.0, layer.shape[1], layer.shape[0])
    with rasterio.open(path, "w", **grid.profile(4, "float32", np.nan)) as out:
        out.write(bands)
    return path


def test_land_is_what_sentinel_2_sees_regularly(tmp_path: Path) -> None:
    readings = np.array([[50.0, 50.0], [5.0, 4.0]])
    tif = _composite(tmp_path / "s.tif", np.ones((2, 2)), readings)
    land, _ = _land(tif)
    # 10 % of the most-seen pixels' 50 readings
    assert land.tolist() == [[1, 1], [1, 0]]


def test_tile_overlap_does_not_turn_land_into_water(tmp_path: Path) -> None:
    readings = np.full((20, 20), 20.0)
    readings[:, 18:] = 80.0  # seen four times as often where tiles overlap
    tif = _composite(tmp_path / "s.tif", np.ones((20, 20)), readings)
    assert _land(tif)[0].min() == 1


def test_a_cold_reading_at_sea_stays_out_of_the_layer(tmp_path: Path) -> None:
    layer = np.array([[30.0, 30.0], [-24.0, -24.0]])
    readings = np.array([[40.0, 40.0], [1.0, 1.0]])
    tif = _composite(tmp_path / "s.tif", layer, readings)
    land = _land(tif)
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 20.0, 1, 1)
    assert _land_means(tif, land, lattice)[0][0, 0] == pytest.approx(30.0)
    assert _block_mean(*land, lattice)[0, 0] == pytest.approx(0.5)


def test_population_splits_across_squares_and_conserves() -> None:
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 1000.0, 2, 2)
    # a 1 km cell with 750 m of its width in the west and of its height in the north
    utm = box(s2.WEST + 250, s2.NORTH - 1250, s2.WEST + 1250, s2.NORTH - 250)
    geometry = gpd.GeoSeries([utm], crs=s2.CRS).to_crs(4326).iloc[0]
    cell = s2.feature("grid_cell", "c", geometry)
    grid = s2.upstream("raster_grid", [cell])
    grid.applied["observations"] = [_Observation(cell.id, 1600.0)]  # type: ignore[index]
    density = _density(grid, [cell], [geometry], lattice)
    np.testing.assert_allclose(density, [[900, 300], [300, 100]], rtol=1e-5)
    assert density.sum() == pytest.approx(1600.0)  # squares of 1 km²


def test_a_cell_with_no_population_observation_counts_zero() -> None:
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 400.0, 1, 1)
    counted = s2.feature("grid_cell", "a", s2.utm_box(0, 200))
    silent = s2.feature("grid_cell", "b", s2.utm_box(200, 400))
    grid = s2.upstream("raster_grid", [counted, silent])
    grid.applied["observations"] = [_Observation(counted.id, 16.0)]  # type: ignore[index]
    geometries = [s2.utm_box(0, 200), s2.utm_box(200, 400)]
    density = _density(grid, [counted, silent], geometries, lattice)
    assert density[0, 0] == pytest.approx(16.0 / 0.16)


def test_no_cells_is_no_people() -> None:
    lattice = Grid(s2.CRS, s2.WEST, s2.NORTH, 400.0, 1, 1)
    grid = s2.upstream("raster_grid", [])
    assert _density(grid, [], [], lattice).tolist() == [[0.0]]


def test_the_zones_are_not_taken_for_the_old_metric_copy(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """At 100 m the lattice is the very grid that copy was cached by, nearest-resampled."""
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED | {"scale_m": 100.0})
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    zones = next(
        artifact.root_path
        for artifact in batch.required_artifacts
        if artifact.members[0].member_name == "lcz.tif"
    )
    west, south, east, north = s2.utm_box(0, 400).bounds
    bounds = transform_bounds("EPSG:4326", s2.CRS, west, south, east, north)
    old_key = canonical_digest(
        {
            "recipe": RECIPE_VERSION,
            "sensor": "lcz",
            "grid": Grid.covering(s2.CRS, bounds, 100.0).__dict__,
            "source": lcz.URL,
        }
    )
    assert old_key[:16] not in str(zones)


def test_a_land_share_reaches_the_cells_and_a_scene_free_season_has_none(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    setup["scenes"]["sentinel-2-c1-l2a"].clear()
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    assert ("grid_cell", "heat_land_share") in batch.retired_observation_scopes
    assert "lst_c" in batch.details_json["keys_written"]


def test_each_age_band_of_the_country_is_read(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    UrbanHeatLoader().derive(context, setup["upstreams"])
    assert len(setup["urls"]) == 20
    assert setup["urls"][2] == (
        "https://data.worldpop.org/GIS/AgeSex_structures/Global_2015_2030/R2025A/2025/"
        "ITA/v1/1km_ua/constrained/ita_t_05_2025_CN_1km_R2025A_UA_v1.tif"
    )
    assert setup["urls"][-1].endswith("ita_t_90_2025_CN_1km_R2025A_UA_v1.tif")


def test_a_repair_downloads_no_country_again(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    """A repair rebuilds outputs; WorldPop's files are a source, as image blocks are."""
    loader, context = UrbanHeatLoader(), s2.context(tmp_path, **FIXED)
    loader.derive(context, setup["upstreams"])
    asked = len(setup["urls"])
    repair = context.model_copy(update={"force_refresh": True})
    loader.derive(repair, setup["upstreams"])
    assert len(setup["urls"]) == asked


def test_a_repair_reads_the_zone_map_once_and_fresh_sources_read_it_again(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The zone map is a source too: a repair rebuilds the composites, not its clip."""
    clips: list[Path] = []
    clip = lcz.clip

    def counted(lattice: Grid, out: Path) -> None:
        clips.append(out)
        clip(lattice, out)

    monkeypatch.setattr(lcz, "clip", counted)
    loader, context = UrbanHeatLoader(), s2.context(tmp_path, **FIXED)
    loader.derive(context, setup["upstreams"])
    repair = context.model_copy(update={"force_refresh": True})
    repaired = loader.derive(repair, setup["upstreams"])
    assert len(clips) == 1
    assert repaired.details_json["lcz_cache"] == "hit"
    assert repaired.details_json["landsat_composite_cache"] == "forced"
    fresh = repair.model_copy(update={"source_update_mode": "force_redownload"})
    loader.derive(fresh, setup["upstreams"])
    assert len(clips) == 2


def test_fresh_sources_download_the_country_again(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    loader, context = UrbanHeatLoader(), s2.context(tmp_path, **FIXED)
    loader.derive(context, setup["upstreams"])
    asked = len(setup["urls"])
    fresh = context.model_copy(
        update={"force_refresh": True, "source_update_mode": "force_redownload"}
    )
    loader.derive(fresh, setup["upstreams"])
    assert len(setup["urls"]) == 2 * asked


def test_a_year_past_the_product_reads_its_last_year(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED | {"year": 2031})
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    assert batch.details_json["worldpop"]["year"] == 2030


def test_a_neighbour_without_a_product_is_named_and_left_out(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    download = _age_structure._download_worldpop_member

    def published(url: str, dest: Path, *, timeout_s: float) -> None:
        if "/VAT/" in url:
            raise DownloadHTTPError("no such file", status_code=404)
        download(url, dest, timeout_s=timeout_s)

    monkeypatch.setattr(_age_structure, "_download_worldpop_member", published)
    monkeypatch.setattr(
        _population_countries, "countries_reaching", lambda region: ["ITA", "VAT"]
    )
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    worldpop = batch.details_json["worldpop"]
    assert worldpop["countries"] == ["ITA"]
    assert worldpop["countries_without_product"] == ["VAT"]
    assert _values(batch)[setup["west"], "popv_pct"] == pytest.approx(40.0)


def test_a_region_no_country_reaches_writes_no_age_structure(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_population_countries, "countries_reaching", lambda region: [])
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    assert batch.details_json["worldpop"]["countries"] == []
    assert not {"popv_pct", "cdr"} & set(batch.details_json["keys_written"])


def test_without_its_grdi_copy_a_deployment_writes_neither_layer_and_says_why(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    assert batch.details_json["grdi"] == {
        "version": "v1",
        "missing_files": ["povmap-grdi-v1_SHDI.tif", "povmap-grdi-v1_IMR.tif"],
    }
    assert not {"shdi", "imr"} & set(batch.details_json["keys_written"])


def test_the_deployments_grdi_copy_reaches_the_cells(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    s2.grdi_copy(tmp_path, monkeypatch)
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    v, west, east = _values(batch), setup["west"], setup["east"]
    assert v[west, "shdi"] == pytest.approx(s2.GRDI_SHDI)
    assert v[west, "imr"] == pytest.approx(s2.GRDI_IMR)
    assert v[east, "shdi"] is None
    assert v[east, "imr"] is None
    assert batch.details_json["grdi"]["missing_files"] == []


def test_half_a_grdi_copy_writes_neither_layer(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = s2.grdi_copy(tmp_path, monkeypatch)
    (root / "imr.tif").unlink()
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    assert batch.details_json["grdi"]["missing_files"] == ["imr.tif"]
    assert not {"shdi", "imr"} & set(batch.details_json["keys_written"])


def test_a_file_that_is_not_grdis_fails_the_run(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = s2.grdi_copy(tmp_path, monkeypatch)
    with (root / "shdi.tif").open("ab") as file:
        file.write(b"\0")
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    with pytest.raises(ValueError, match="sha256"):
        UrbanHeatLoader().derive(context, setup["upstreams"])


def test_a_region_outside_grdi_has_no_layers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = s2.grdi_copy(tmp_path, monkeypatch)
    assert _grdi.read(root, (100.0, 0.0, 101.0, 1.0)) is None


def test_a_grdi_copy_put_there_later_moves_the_source(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    params = UrbanHeatLoader.resolve_runtime_params(
        {"year": 2025, **FIXED}, setup["upstreams"]
    )

    def source() -> Any:
        return UrbanHeatLoader.resolve_source_with_context(
            params,
            cache_catalog_path=None,
            cache_enabled=False,
            source_update_mode="use_available",
        )

    before = source().identity_sha256
    s2.grdi_copy(tmp_path, monkeypatch)
    assert source().identity_sha256 != before


def test_a_stalled_download_is_tried_again(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    download = _age_structure._download_worldpop_member
    stalls = ["once"]

    def stalled(url: str, dest: Path, *, timeout_s: float) -> None:
        if stalls:
            stalls.clear()
            raise httpx.ReadTimeout("stalled")
        download(url, dest, timeout_s=timeout_s)

    monkeypatch.setattr(_age_structure, "_download_worldpop_member", stalled)
    monkeypatch.setattr(
        _age_structure, "_RETRY", _age_structure.RetryPolicy(initial_delay_seconds=0.0)
    )
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    assert not stalls
    assert "popv_pct" in batch.details_json["keys_written"]


def test_a_failed_download_fails_the_run(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(url: str, dest: Path, *, timeout_s: float) -> None:
        raise DownloadHTTPError("server error", status_code=503)

    monkeypatch.setattr(_age_structure, "_download_worldpop_member", refused)
    context = s2.context(tmp_path, metric_crs=s2.CRS, **FIXED)
    with pytest.raises(DownloadHTTPError):
        UrbanHeatLoader().derive(context, setup["upstreams"])


def test_the_season_comes_from_the_climate_of_the_region(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chelsa, "URL", s2.chelsa_months(tmp_path, hottest_first=7))
    context = s2.context(
        tmp_path, metric_crs=s2.CRS, season="chelsa_tasmax", scale_m=200.0
    )
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    assert batch.details_json["hot_season"] == ["2025-07-01", "2025-11-01"]
    assert len(batch.details_json["monthly_tasmax"]) == 12


def test_the_source_is_the_season_and_both_scene_lists(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chelsa, "URL", s2.chelsa_months(tmp_path, hottest_first=7))
    params = UrbanHeatLoader.resolve_runtime_params({"year": 2025}, setup["upstreams"])

    def source() -> Any:
        return UrbanHeatLoader.resolve_source_with_context(
            params,
            cache_catalog_path=None,
            cache_enabled=False,
            source_update_mode="use_available",
        )

    found = source()
    assert found.metadata["hot_season"] == ["2025-07-01", "2025-11-01"]
    assert source().identity_sha256 == found.identity_sha256
    for sensor in ("landsat-c2-l2", "sentinel-2-c1-l2a"):
        setup["scenes"][sensor] = []
        assert source().identity_sha256 != found.identity_sha256


def test_a_later_year_takes_the_last_season_that_has_ended(
    tmp_path: Path, setup: dict[str, Any]
) -> None:
    today = date.today()
    context = s2.context(
        tmp_path, metric_crs=s2.CRS, **FIXED | {"year": today.year + 1}
    )
    batch = UrbanHeatLoader().derive(context, setup["upstreams"])
    assert date.fromisoformat(batch.details_json["hot_season"][1]) <= today


def test_every_project_plans_the_loader() -> None:
    assert UrbanHeatLoader in planned_loader_classes(make_project_config())


def test_a_failed_heat_step_does_not_stop_the_run() -> None:
    assert UrbanHeatLoader.__loader_spec__.required is False  # type: ignore[attr-defined]


def test_a_stored_switch_is_dropped_on_read_and_refused_in_an_import() -> None:
    stored = make_project_config().model_dump(mode="json", by_alias=True)
    stored["urban_heat"] = {"enabled": False, "scale_m": 500}

    config = project_config_from_stored_json(json.dumps(stored))

    assert config.urban_heat == UrbanHeatConfig(scale_m=500)
    assert UrbanHeatLoader in planned_loader_classes(config)
    with pytest.raises(ValidationError, match="enabled"):
        ProjectConfig.model_validate(stored)


def test_the_loader_is_planned_after_the_grid() -> None:
    config = make_project_config().model_copy(
        update={
            "urban_heat": UrbanHeatConfig(scale_m=500),
            "metric_crs": CRSReference(id="EPSG:32633"),
        }
    )
    config.region.buffer_m = 1600
    plan = planned_loader_classes(config)
    roles = [c.__loader_spec__.integration_role for c in plan]  # type: ignore[attr-defined]
    assert roles.index("urban_heat") > roles.index("raster_grid")
    params = loader_settings_identities(config)["urban_heat"]
    assert params["year"] == config.target_year
    assert params["scale_m"] == 500
    # the squares sit in the region's own UTM zone, whatever the project's metric CRS
    assert "metric_crs" not in params
    assert params["region_record_ref"] == "project_region"
    assert params["acquisition_region_record_ref"] != "project_region"


def test_an_explicit_year_is_used_as_given() -> None:
    config = make_project_config().model_copy(
        update={"urban_heat": UrbanHeatConfig(year=2019)}
    )
    assert loader_settings_identities(config)["urban_heat"]["year"] == 2019
