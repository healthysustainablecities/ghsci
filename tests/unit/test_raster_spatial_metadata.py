"""Tier 2 — the raw-zone inventory's STAC-shaped footprint keys.

``RasterGridLoader.external_file_reports`` records ``crs`` / ``bbox`` / ``gsd``
/ ``resolution`` on ``file_asset.metadata_json`` so the Data page can show the
raster's footprint. Per ``05_DATA_PIPELINE.md`` "Per-asset metadata (STAC
alignment)" those are STAC's own key names, and ``bbox`` is EPSG:4326.

Best-effort is the load-bearing part: an unreadable raster must still get an
inventory row, so a failure here yields no keys rather than an exception.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from ghsci.loaders.builtins.raster_grid import (
    RasterGridLoader,
    _raster_spatial_metadata,
)


def _write_raster(
    path: Path,
    *,
    origin: tuple[float, float],
    pixel_size: float,
    crs: str,
) -> None:
    pixels = np.ones((4, 4), dtype="float32")
    profile: dict[str, Any] = {
        "driver": "GTiff",
        "height": 4,
        "width": 4,
        "count": 1,
        "dtype": pixels.dtype,
        "crs": crs,
        "transform": from_origin(origin[0], origin[1], pixel_size, pixel_size),
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(pixels, 1)


def test_geographic_raster_records_crs_bbox_and_nominal_gsd(tmp_path: Path) -> None:
    path = tmp_path / "wgs84.tif"
    # 4x4 pixels of 0.001° from (10.0, 45.0) going south/east.
    _write_raster(path, origin=(10.0, 45.0), pixel_size=0.001, crs="EPSG:4326")

    meta = _raster_spatial_metadata(str(path))

    assert meta["crs"] == "EPSG:4326"
    assert meta["bbox"] == pytest.approx([10.0, 44.996, 10.004, 45.0], abs=1e-6)
    assert meta["resolution"] == "0.001° × 0.001°"
    # 0.001° at 45°N ≈ 111320 * 0.001 * cos(45°) ≈ 78.7 m. Nominal, per STAC.
    assert meta["gsd"] == pytest.approx(78.7, abs=0.5)


def test_projected_raster_reports_bbox_in_wgs84_and_gsd_in_metres(
    tmp_path: Path,
) -> None:
    """A footprint in native metres is unusable to a web map, so it is reprojected."""
    path = tmp_path / "webmercator.tif"
    _write_raster(path, origin=(0.0, 5_000_000.0), pixel_size=100.0, crs="EPSG:3857")

    meta = _raster_spatial_metadata(str(path))

    assert meta["crs"] == "EPSG:3857"
    assert meta["gsd"] == pytest.approx(100.0)
    assert meta["resolution"] == "100 × 100 metre"
    west, south, east, north = meta["bbox"]
    # EPSG:3857 x=0 is the prime meridian; y=5e6 is ~40.9°N. Degrees, not metres.
    assert west == pytest.approx(0.0, abs=1e-6)
    assert north == pytest.approx(40.98, abs=0.1)
    assert -90 <= south <= 90 and -180 <= east <= 180


def test_unreadable_source_yields_no_keys_and_does_not_raise(tmp_path: Path) -> None:
    not_a_raster = tmp_path / "broken.tif"
    not_a_raster.write_bytes(b"not a geotiff")
    assert _raster_spatial_metadata(str(not_a_raster)) == {}
    assert _raster_spatial_metadata(str(tmp_path / "missing.tif")) == {}


def test_external_file_reports_carries_the_footprint(tmp_path: Path) -> None:
    """The report's metadata_json is spread verbatim into the file_asset row, so
    recording here is a data change rather than a schema change."""
    path = tmp_path / "wgs84.tif"
    _write_raster(path, origin=(10.0, 45.0), pixel_size=0.001, crs="EPSG:4326")

    (report,) = RasterGridLoader.external_file_reports({"source_path": str(path)})

    assert report.format == "geotiff"
    assert report.metadata_json["crs"] == "EPSG:4326"
    assert len(report.metadata_json["bbox"]) == 4


def test_external_file_reports_keeps_the_fetch_intent(tmp_path: Path) -> None:
    """Footprint keys must not displace the auto-fetch provenance already recorded."""
    path = tmp_path / "wgs84.tif"
    _write_raster(path, origin=(10.0, 45.0), pixel_size=0.001, crs="EPSG:4326")

    resolved = {"provider": "worldpop", "year": 2025, "release": "R2025A"}
    (report,) = RasterGridLoader.external_file_reports(
        {
            "source_path": str(path),
            "fetch": {"provider": "worldpop", "year": 2024},
            "fetch_resolved": resolved,
        }
    )

    # The product the file IS, not the year a project happened to ask for.
    assert report.metadata_json["fetch"] == resolved
    assert report.metadata_json["crs"] == "EPSG:4326"


def test_external_file_reports_without_a_source_path_reports_nothing() -> None:
    assert RasterGridLoader.external_file_reports({}) == []
