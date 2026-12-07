"""Green's yearly NDVI as legacy's Earth Engine expression (fake transport)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest
import rasterio
import shapely

from ghsci.imagery import earth_engine_client, green_ee
from ghsci.roi._geometry import resolve_metric_crs
from ghsci.spatial.geo import reproject

pytestmark = pytest.mark.unit

REGION_4326 = shapely.box(-15.45, 28.10, -15.40, 28.15)
CRS = resolve_metric_crs(REGION_4326, None)
REGION_METRIC = reproject(REGION_4326, src_crs="EPSG:4326", dst_crs=CRS)
BOUNDS = (-15.47, 28.08, -15.38, 28.17)


@pytest.fixture(autouse=True)
def _no_expressions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Building an expression needs a started session; these tests run on a stand-in.
    (The two masks' expressions differ in the live tests.)"""
    monkeypatch.setattr(green_ee, "ee", MagicMock())
    monkeypatch.setattr(earth_engine_client, "connect", lambda: None)


def _fake_geotiff(
    ndvi: float,
    count: int,
    hole: tuple[int, int] | None = None,
    count_hole: tuple[int, int] | None = None,
) -> Any:
    def fake(
        image: Any,
        crs: str,
        transform: tuple[float, ...],
        width: int,
        height: int,
        dest: Path,
    ) -> None:
        band = np.full((height, width), ndvi, "float32")
        counts = np.full((height, width), count, "float32")
        if hole:
            band[hole] = -9999
        if count_hole:
            counts[count_hole] = -9999
        with rasterio.open(
            dest,
            "w",
            driver="GTiff",
            width=width,
            height=height,
            count=2,
            dtype="float32",
            crs=crs,
            transform=rasterio.Affine(*transform),
        ) as dst:
            dst.write(band, 1)
            dst.write(counts, 2)

    return fake


def test_search_bounds_buffer_the_region_by_1600_m() -> None:
    w, s, e, n = green_ee.search_bounds(REGION_4326, CRS)
    assert w < -15.45 - 0.014 and e > -15.40 + 0.014  # 1,600 m ~ 0.0163 deg at 28 N
    assert s < 28.10 - 0.014 and n > 28.15 + 0.014


def test_build_keeps_the_region_and_both_bands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(earth_engine_client, "geotiff", _fake_geotiff(0.5, 7))
    g = green_ee.grid(REGION_METRIC, CRS)
    green_ee.build(2025, BOUNDS, ["a"], REGION_METRIC, g, "qa60", tmp_path / "n.tif")
    with rasterio.open(tmp_path / "n.tif") as src:
        ndvi, count = src.read(1), src.read(2)
    inside = green_ee.inside(REGION_METRIC, g)
    assert np.all(ndvi[inside] == 0.5) and np.isnan(ndvi[~inside]).all()
    assert np.all(count[inside] == 7)


def _built(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **holes: tuple[int, int]
) -> tuple[Any, Any, Any]:
    monkeypatch.setattr(earth_engine_client, "geotiff", _fake_geotiff(0.5, 3, **holes))
    g = green_ee.grid(REGION_METRIC, CRS)
    green_ee.build(2025, BOUNDS, ["a"], REGION_METRIC, g, "scl", tmp_path / "n.tif")
    with rasterio.open(tmp_path / "n.tif") as src:
        return green_ee.inside(REGION_METRIC, g), src.read(1), src.read(2)


def test_no_data_value_inside_the_region_becomes_nan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    g = green_ee.grid(REGION_METRIC, CRS)
    at = tuple(np.argwhere(green_ee.inside(REGION_METRIC, g))[0])
    inside, ndvi, count = _built(monkeypatch, tmp_path, hole=at)  # type: ignore[arg-type]
    assert inside[at] and np.isnan(ndvi[at])
    others = inside.copy()
    others[at] = False
    assert np.all(ndvi[others] == 0.5)
    assert not (ndvi == -9999).any() and np.all(count[inside] == 3)


def test_a_negative_count_is_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    g = green_ee.grid(REGION_METRIC, CRS)
    at = tuple(np.argwhere(green_ee.inside(REGION_METRIC, g))[0])
    _, _, count = _built(monkeypatch, tmp_path, count_hole=at)  # type: ignore[arg-type]
    assert count[at] == 0 and count.min() == 0


def test_scene_ids_are_sorted_product_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(earth_engine_client, "info", lambda obj: ["b", "a"])
    assert green_ee.scene_ids(2025, BOUNDS, 90.0) == ["a", "b"]


def test_images_by_product_id_asks_for_those_ids_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(earth_engine_client, "info", lambda obj: ["b"])
    assert green_ee.images_by_product_id(2025, BOUNDS, ["a", "b"]) == ["b"]
    green_ee.ee.Filter.inList.assert_called_with("PRODUCT_ID", ["a", "b"])  # type: ignore[attr-defined]
    assert green_ee.images_by_product_id(2025, BOUNDS, []) == []


def _narrowed_before_the_id_filter() -> None:
    """The collection was cut to the year and the bounds before ``inList``: on the
    whole collection an id filter is a scan of every Sentinel-2 scene."""
    ee = green_ee.ee
    ee.ImageCollection.assert_called_once_with(green_ee.COLLECTION)  # type: ignore[attr-defined]
    ee.Geometry.Rectangle.assert_called_once_with(list(BOUNDS))  # type: ignore[attr-defined]
    bounded = ee.ImageCollection.return_value.filterBounds  # type: ignore[attr-defined]
    bounded.assert_called_once_with(ee.Geometry.Rectangle.return_value)  # type: ignore[attr-defined]
    dated = bounded.return_value.filterDate
    dated.assert_called_once_with("2025-01-01", "2026-01-01")
    dated.return_value.filter.assert_called_once_with(ee.Filter.inList.return_value)  # type: ignore[attr-defined]


def test_the_id_lookup_is_narrowed_to_the_year_and_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(earth_engine_client, "info", lambda obj: ["a"])
    green_ee.images_by_product_id(2025, BOUNDS, ["a"])
    _narrowed_before_the_id_filter()


def test_the_build_is_narrowed_to_the_year_and_bounds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(earth_engine_client, "geotiff", _fake_geotiff(0.5, 7))
    g = green_ee.grid(REGION_METRIC, CRS)
    green_ee.build(2025, BOUNDS, ["a"], REGION_METRIC, g, "qa60", tmp_path / "n.tif")
    _narrowed_before_the_id_filter()


def test_no_metric_crs_uses_the_local_utm_zone() -> None:
    assert green_ee.grid(REGION_METRIC, CRS).res == 50.0
    assert CRS == "EPSG:32628"
