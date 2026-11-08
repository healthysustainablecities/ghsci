"""One share function for any boundary (ADR 0021, Decision 1)."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely import segmentize
from shapely.geometry import box

from ghsci.loaders.builtins._grid_allocation import boundary_shares
from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams
from ghsci.storage.ids import FeatureTypeId

pytestmark = pytest.mark.unit

# Densified like the stored cell footprints: geodesic edges of a bare box would bend.
_WHOLE = segmentize(box(0.0, 0.0, 0.1, 0.1), 0.001)
_LEFT = segmentize(box(0.0, 0.0, 0.05, 0.1), 0.001)
_RIGHT = segmentize(box(0.05, 0.0, 0.1, 0.1), 0.001)


def _params(path: Path) -> RasterGridLoaderParams:
    return RasterGridLoaderParams.model_validate(
        {
            "source_path": str(path),
            "feature_type_id": str(FeatureTypeId(uuid4())),
            "attribute_key": "population_total",
            "unit": "people",
        }
    )


def _raster(tmp_path: Path, left_people: float) -> Path:
    data = np.zeros((10, 10), dtype="float32")
    data[:, :5] = left_people
    path = tmp_path / "pop.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=10,
        width=10,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(0.0, 0.1, 0.01, 0.01),
        nodata=-200.0,
    ) as dst:
        dst.write(data, 1)
    return path


def _shares(path: Path, boundary, *, people=1000.0, cells_are_pixels=False):
    with rasterio.open(path) as src:
        return boundary_shares(
            [_WHOLE],
            [people],
            boundary,
            src=None if cells_are_pixels else src,
            params=_params(path),
            source_profile=None,
            cells_are_pixels=cells_are_pixels,
        )


def test_halves_add_up_to_the_whole(tmp_path: Path) -> None:
    path = _raster(tmp_path, 20.0)
    whole_a, whole_p = _shares(path, _WHOLE)
    left_a, left_p = _shares(path, _LEFT)
    right_a, right_p = _shares(path, _RIGHT)
    assert abs(left_p[0] + right_p[0] - whole_p[0]) < 1e-12
    assert abs(left_a[0] + right_a[0] - whole_a[0]) < 1e-12


def test_coarse_cell_people_follow_pixels(tmp_path: Path) -> None:
    area, people = _shares(_raster(tmp_path, 20.0), _LEFT)
    assert area == pytest.approx([0.5], abs=1e-9)
    assert people == pytest.approx([1.0], abs=1e-9)


def test_cells_are_pixels_uses_area(tmp_path: Path) -> None:
    area, people = _shares(_raster(tmp_path, 20.0), _LEFT, cells_are_pixels=True)
    assert people == area


def test_empty_cell_keeps_area_share(tmp_path: Path) -> None:
    area, people = _shares(_raster(tmp_path, 0.0), _LEFT, people=0.0)
    assert people == area
