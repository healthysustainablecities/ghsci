"""Heat's season and layers as legacy's Earth Engine expressions (fake transport).

Whether the expressions compute what legacy's do is proven live, against legacy's own
runs (``tests/integration/test_heat_layers_live.py``); these tests pin what is sent and
how the answers are written.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest
import rasterio
import shapely

from ghsci.imagery import earth_engine_client, heat_ee, legacy_grid
from ghsci.imagery.grid import Grid
from ghsci.spatial.geo import reproject

pytestmark = pytest.mark.unit

REGION = shapely.box(-15.45, 28.10, -15.40, 28.15)
BUFFERED = REGION.buffer(0.02)
CRS = "EPSG:32628"


@pytest.fixture
def ee(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """A stand-in for Earth Engine: building an expression needs a started session."""
    fake = MagicMock()
    monkeypatch.setattr(heat_ee, "ee", fake)
    monkeypatch.setattr(earth_engine_client, "connect", lambda: None)
    return fake


def _answers(monkeypatch: pytest.MonkeyPatch, *answers: Any) -> list[Any]:
    asked: list[Any] = []
    replies = iter(answers)

    def info(obj: Any) -> Any:
        asked.append(obj)
        return next(replies)

    monkeypatch.setattr(earth_engine_client, "info", info)
    return asked


def test_geometries_simplify_by_100m(ee: MagicMock) -> None:
    g = heat_ee.geometries(REGION, BUFFERED)
    region, buffered = (c.return_value for c in [ee.Geometry] * 2)
    assert [c.args[0]["type"] for c in ee.Geometry.call_args_list] == ["Polygon"] * 2
    assert all(c.args[1:] == ("EPSG:4326", False) for c in ee.Geometry.call_args_list)
    assert g.region is region
    region.simplify.assert_any_call(maxError=100)
    assert g.search is buffered.simplify.return_value.bounds.return_value


def test_monthly_means_take_one_info_call(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    months = [float(m) for m in range(12)]
    asked = _answers(monkeypatch, months)
    g = heat_ee.geometries(REGION, BUFFERED)
    assert heat_ee.monthly_day_max(g, 2025, 1000.0) == months
    assert len(asked) == 1
    ee.ImageCollection.assert_called_with("MODIS/061/MOD11A1")
    ee.ImageCollection.return_value.filterDate.assert_called_with(
        "2020-01-01", "2025-01-01"
    )


def test_monthly_gap_names_the_month(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(monkeypatch, [1.0] * 6 + [None] + [1.0] * 5)
    with pytest.raises(ValueError, match="month 7 of 2020 to 2024"):
        heat_ee.monthly_day_max(heat_ee.geometries(REGION, BUFFERED), 2025, 1000.0)


def test_scene_ids_are_sorted(ee: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(monkeypatch, ["b", "a"])
    g = heat_ee.geometries(REGION, BUFFERED)
    assert heat_ee.scene_ids("landsat_lst", ("2025-05-01", "2025-09-01"), g) == [
        "a",
        "b",
    ]
    ee.ImageCollection.assert_called_with("LANDSAT/LC08/C02/T1_L2")


def test_withdrawn_id_is_not_held(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(monkeypatch, ["a"])
    g = heat_ee.geometries(REGION, BUFFERED)
    window = ("2025-05-01", "2025-09-01")
    assert heat_ee.held("sentinel2", window, g, ["a", "gone"]) == ["a"]
    assert heat_ee.held("sentinel2", window, g, []) == []


def _grids() -> dict[str, Any]:
    region = shapely.box(500_200.0, 5_000_300.0, 502_700.0, 5_001_900.0)
    points = legacy_grid.grids(region, region.buffer(1600.0), CRS)
    return {name: legacy_grid.grid_of(p) for name, p in points.items()}


def _fake_cells(hole: tuple[int, int]) -> Any:
    def fake(image: Any, grid: Grid, bands: list[str]) -> np.ndarray:
        values = np.full((4, *grid.shape), 0.5)
        values[1::2] = 1.0  # masks
        values[0][hole] = np.nan
        values[1][hole] = 0.0
        return values

    return fake


def test_build_writes_both_grids_with_mask_bands(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, int, int]] = []
    fake = _fake_cells((0, 0))

    def cells(image: Any, grid: Grid, bands: list[str]) -> np.ndarray:
        calls.append((grid.crs, grid.width, grid.height))
        return np.asarray(fake(image, grid, bands))

    monkeypatch.setattr(earth_engine_client, "cells", cells)
    grids = _grids()
    g = heat_ee.geometries(REGION, BUFFERED)
    ids = {"landsat_lst": ["a"], "landsat_toa": ["b"]}
    bands = heat_ee.build(
        "landsat", ("2025-05-01", "2025-09-01"), g, ids, grids, tmp_path
    )
    assert bands == ["lst", "lst_mask", "albedo", "albedo_mask"]
    assert calls == [(grid.crs, grid.width, grid.height) for grid in grids.values()]
    assert sorted(p.name for p in tmp_path.glob("*.tif")) == [
        "cells.tif",
        "lattice.tif",
    ]


def test_export_marks_no_value_as_nan(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(earth_engine_client, "cells", _fake_cells((0, 1)))
    grids = _grids()
    heat_ee.build(
        "sentinel2",
        ("2025-05-01", "2025-09-01"),
        heat_ee.geometries(REGION, BUFFERED),
        {"sentinel2": ["a"]},
        grids,
        tmp_path,
    )
    with rasterio.open(tmp_path / "cells.tif") as src:
        assert src.dtypes[0] == "float64"
        ndvi, mask = src.read(1), src.read(2)
    assert np.isnan(ndvi[0, 1]) and mask[0, 1] == 0.0
    assert ndvi[0, 0] == 0.5 and mask[0, 0] == 1.0


IDS = {
    "landsat_lst": ["l"],
    "landsat_toa": ["t"],
    "sentinel2": ["s"],
    "lcz": ["lcz_1"],
    "worldpop": ["ESP_2020"],
}


#: The region as Earth Engine holds it (``heat_ee.geometries(...).region``).
REGION_EE = object()


def _fake_inputs_cells(image: Any, grid: Grid, bands: list[str]) -> np.ndarray:
    return np.ones((len(bands), *grid.shape))


def _inputs(ee: MagicMock, monkeypatch: pytest.MonkeyPatch, dest: Path) -> list[str]:
    monkeypatch.setattr(earth_engine_client, "cells", _fake_inputs_cells)
    ee.reset_mock()
    return heat_ee.inputs(IDS, _grids(), dest, REGION_EE)


def test_inputs_export_unclipped_masks(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bands = _inputs(ee, monkeypatch, tmp_path)
    assert bands == [
        b
        for k in ("lcz", "popv", "cdr", "shdi", "imr", "region")
        for b in (k, f"{k}_mask")
    ]
    assert ".mask()" in str(ee.mock_calls)
    assert sorted(p.name for p in tmp_path.glob("*.tif")) == [
        "cells.tif",
        "lattice.tif",
    ]


def test_images_are_clipped_only_to_each_grids_footprint(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Earth Engine reads nothing of a global asset (SHDI, IMR) on a grid in a CRS
    # that cannot hold the globe (EPSG:5635): a bounded footprint first, in degrees,
    # one cell wider than the grid so no value on it changes
    grids = _grids()
    _inputs(ee, monkeypatch, tmp_path)
    boxes = [c.args for c in ee.Geometry.Rectangle.call_args_list]
    assert len(boxes) == len(grids)
    for (coords, crs, geodesic), grid in zip(boxes, grids.values(), strict=True):
        assert (crs, geodesic) == ("EPSG:4326", False)
        cell = shapely.box(
            grid.west - grid.res,
            grid.north - grid.res * (grid.height + 1),
            grid.west + grid.res * (grid.width + 1),
            grid.north + grid.res,
        )
        assert shapely.box(*coords).contains(
            reproject(cell, src_crs=grid.crs, dst_crs="EPSG:4326")
        )
    clips = [c for c in ee.mock_calls if c[0].endswith(".clip")]
    # every image on every grid, only there; and the region's constant once
    assert len(clips) == 6 * len(grids) + 1


def test_inputs_export_earth_engines_own_region_mask(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # its clip mask approximates the region's share of a square (eight scanlines,
    # 1/255 steps); legacy's sub-indices weigh their inputs by it
    _inputs(ee, monkeypatch, tmp_path)
    ee.Image.constant.assert_any_call(1)
    ee.Image.constant.return_value.clip.assert_called_once_with(REGION_EE)


def test_popv_masks_zero(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _inputs(ee, monkeypatch, tmp_path)
    assert ".neq(0)" in str(ee.mock_calls)


def test_inputs_read_only_pinned_images(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _inputs(ee, monkeypatch, tmp_path)
    pinned = [c.args for c in ee.Filter.inList.call_args_list]
    assert ("system:index", ["lcz_1"]) in pinned
    assert ("system:index", ["ESP_2020"]) in pinned
    called = [c.args[0] for c in ee.ImageCollection.call_args_list]
    assert heat_ee.LCZ in called and heat_ee.WORLDPOP in called


def test_ranges_are_one_info_call(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = ("lst", "lsa", "ndvi", "ndbi", "lcz", "popv")
    reply: dict[str, float | None] = {
        f"{k}_{end}": v for k in keys for end, v in (("min", 1.0), ("max", 2.0))
    }
    reply["popv_min"] = reply["popv_max"] = None
    reply["lcz_max"] = 1.0  # one value: nothing can be scored on it
    asked = _answers(monkeypatch, reply)
    found = heat_ee.ranges(
        ("2025-05-01", "2025-09-01"), heat_ee.geometries(REGION, BUFFERED), IDS, 1000.0
    )
    assert len(asked) == 1
    assert set(found) == set(keys)
    assert found["lst"] == (1.0, 2.0)
    assert found["popv"] is None
    assert found["lcz"] is None


def test_asset_versions_are_update_times(
    ee: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        earth_engine_client,
        "asset",
        lambda asset: {"updateTime": f"t:{asset.split('/')[-1]}"},
    )
    assert heat_ee.asset_versions() == {
        "shdi": "t:SHDI",
        "imr": "t:IMR",
        "coastlines": "t:OpenStreetMap_GlobalCoastlines",
    }


def test_collection_ids_sorted(ee: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _answers(monkeypatch, ["b", "a"])
    g = heat_ee.geometries(REGION, BUFFERED)
    assert heat_ee.collection_ids("worldpop", g) == ["a", "b"]
    assert len(asked) == 1
    ee.ImageCollection.assert_called_with(heat_ee.WORLDPOP)


def test_water_is_one_call(ee: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    polygons = {"type": "FeatureCollection", "features": []}
    asked = _answers(monkeypatch, polygons)
    assert heat_ee.water(heat_ee.geometries(REGION, BUFFERED)) == polygons
    assert len(asked) == 1
    ee.FeatureCollection.assert_called_with(heat_ee.ASSETS["coastlines"])
