"""One people count for any piece of a cell, region or custom area (ADR 0021)."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely import segmentize
from shapely.geometry import box

from ghsci.loaders.builtins._grid_allocation import (
    pieces_population,
    population_shares,
)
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


def _raster(tmp_path: Path, left_people: float, right_people: float = 0.0) -> Path:
    data = np.full((10, 10), right_people, dtype="float32")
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


def _people(path: Path, pieces) -> list[float]:
    with rasterio.open(path) as src:
        return pieces_population(
            pieces, src=src, params=_params(path), source_profile=None
        )


def test_halves_add_up_to_the_whole(tmp_path: Path) -> None:
    whole, left, right = _people(_raster(tmp_path, 20.0), [_WHOLE, _LEFT, _RIGHT])
    assert abs(left + right - whole) <= 1e-12 * whole


def test_pieces_follow_the_pixels(tmp_path: Path) -> None:
    """All of the people live in the left half."""
    whole, left, right = _people(_raster(tmp_path, 20.0), [_WHOLE, _LEFT, _RIGHT])
    assert whole == pytest.approx(1000.0, rel=1e-9)
    assert left == pytest.approx(1000.0, rel=1e-9)
    assert right == pytest.approx(0.0, abs=1e-9)


def test_each_piece_is_measured_alone(tmp_path: Path) -> None:
    """Measured together or one by one, a piece holds the same people."""
    path = _raster(tmp_path, 20.0)
    together = _people(path, [_LEFT, _RIGHT, _WHOLE])
    alone = [_people(path, [piece])[0] for piece in (_LEFT, _RIGHT, _WHOLE)]
    assert together == pytest.approx(alone, abs=1e-12)


def test_an_empty_raster_holds_no_people(tmp_path: Path) -> None:
    assert _people(_raster(tmp_path, 0.0), [_LEFT]) == [0.0]


# Wholly off the raster, which covers (0, 0)-(0.1, 0.1).
_OFF = segmentize(box(0.2, 0.0, 0.3, 0.1), 0.001)
_OFF_LEFT = segmentize(box(0.2, 0.0, 0.25, 0.1), 0.001)


def test_no_piece_on_the_raster_is_no_coverage(tmp_path: Path) -> None:
    assert _people(_raster(tmp_path, 20.0), [_OFF_LEFT]) is None


def test_a_region_piece_off_the_raster_keeps_its_area_fraction(
    tmp_path: Path,
) -> None:
    path = _raster(tmp_path, 20.0)
    with rasterio.open(path) as src:
        shares = population_shares(
            [_OFF],
            [0.5],
            [1000.0],
            boundary_4326=_OFF_LEFT,
            src=src,
            params=_params(path),
        )
    assert shares == [0.5]


def test_people_share_is_a_fraction_of_pixel_people(tmp_path: Path) -> None:
    """The share divides the piece's pixel people by the cell's pixel people, both
    measured in one call: a stored value that is not the pixel sum (rounded, or
    allocated by another estimator) only says the cell holds people. 1000 of the
    cell's 1500 pixel people are in its left half, whatever the stored 600 says."""
    path = _raster(tmp_path, 20.0, right_people=10.0)
    with rasterio.open(path) as src:
        shares = population_shares(
            [_WHOLE],
            [0.5],
            [600.0],
            boundary_4326=_LEFT,
            src=src,
            params=_params(path),
        )
    assert shares == [pytest.approx(1000.0 / 1500.0, rel=1e-9)]
