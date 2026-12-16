"""One methodology across population products.

GHSL (ESRI:54009, 100 m, on the Standard grid's own lattice) and WorldPop (EPSG:4326,
3 arc-second, a different lattice) are different DATA, so their totals differ. The
METHOD must not: each is read on its own native grid, never resampled, and allocated to
the same Standard-grid cells by the same estimator (an exact block sum when the source
sits on the lattice, an exact area-weighted overlay when it does not), with the same
NoData rules, and nothing in the result depends on which product it came from.

This builds ONE smooth population field, rasterises it natively as each product (the
pixel counts are the field integrated over each pixel's own footprint), runs both through
the real loader, and checks what "consistent" means:

* every cell exists in both, with the same id (the lattice is the system of record, not a
  property of the dataset);
* both conserve their own raster's total exactly (the audit passes on both paths);
* both agree with the field's true integral over the region;
* cell by cell they agree to within what moving a count between two lattices can cost on
  a smooth field, and the aligned (GHSL-like) one is exact.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pyproj
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from tests.unit.test_raster_grid_canonical import (
    _canonical_params,
    _ctx,
    _region_upstream,
)

pytestmark = pytest.mark.unit

# ~3 km x 3.3 km on the coast of Gran Canaria.
_AOI = (-15.430, 28.100, -15.400, 28.130)
_GEOD = pyproj.Geod(ellps="WGS84")
_TO_MOLLWEIDE = pyproj.Transformer.from_crs("EPSG:4326", "ESRI:54009", always_xy=True)
_FROM_MOLLWEIDE = pyproj.Transformer.from_crs("ESRI:54009", "EPSG:4326", always_xy=True)
_SUB = 5  # midpoint sub-samples per axis when integrating the field over a pixel
_WORLDPOP_PIXEL = 0.00083333333


def _density(lon: Any, lat: Any) -> Any:
    """People per km^2: a smooth bump on a base level. Smooth on purpose, so that the
    only error left between two lattices is the one the estimator itself makes."""
    d2 = (lon - -15.415) ** 2 + (lat - 28.115) ** 2
    return 1500.0 + 8000.0 * np.exp(-d2 / (2 * 0.006**2))


def _footprint_km2(lon0: float, lat0: float, lon1: float, lat1: float) -> float:
    area, _ = _GEOD.polygon_area_perimeter(
        [lon0, lon1, lon1, lon0], [lat0, lat0, lat1, lat1]
    )
    return abs(area) / 1e6


def _write(
    path: Path,
    counts: np.ndarray,
    *,
    origin: tuple[float, float],
    pixel: float,
    crs: str,
) -> Path:
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=counts.shape[0],
        width=counts.shape[1],
        count=1,
        dtype="float64",
        crs=crs,
        transform=from_origin(origin[0], origin[1], pixel, pixel),
        nodata=-200.0,
    ) as dst:
        dst.write(counts, 1)
    return path


def _ghsl_like(path: Path) -> Path:
    """The field as GHS-POP R2023A stores it: Mollweide, 100 m, origin on the lattice."""
    xs, ys = _TO_MOLLWEIDE.transform([_AOI[0], _AOI[2]], [_AOI[1], _AOI[3]])
    min_x = math.floor((min(xs) - 600) / 100) * 100.0
    max_y = math.ceil((max(ys) + 600) / 100) * 100.0
    cols = int(math.ceil((max(xs) + 600 - min_x) / 100))
    rows = int(math.ceil((max_y - (min(ys) - 600)) / 100))
    counts = np.zeros((rows, cols))
    offsets = (np.arange(_SUB) + 0.5) / _SUB * 100.0
    for r in range(rows):
        for c in range(cols):
            x = min_x + c * 100.0 + offsets[None, :].repeat(_SUB, 0)
            y = max_y - r * 100.0 - offsets[:, None].repeat(_SUB, 1)
            lon, lat = _FROM_MOLLWEIDE.transform(x, y)
            # The pixel's true footprint: all four corners, reprojected. (Two diagonal
            # corners are not enough: x-lines tilt ~8 m against meridians per 100 m.)
            x0, x1 = min_x + c * 100.0, min_x + (c + 1) * 100.0
            y0, y1 = max_y - (r + 1) * 100.0, max_y - r * 100.0
            corner_lon, corner_lat = _FROM_MOLLWEIDE.transform(
                [x0, x1, x1, x0], [y0, y0, y1, y1]
            )
            area = abs(_GEOD.polygon_area_perimeter(corner_lon, corner_lat)[0]) / 1e6
            counts[r, c] = float(_density(lon, lat).mean()) * area
    return _write(path, counts, origin=(min_x, max_y), pixel=100.0, crs="ESRI:54009")


def _worldpop_like(path: Path) -> Path:
    """The field as WorldPop stores it: WGS84 3 arc-second pixels (0.00083333333 deg)."""
    pad = 0.006
    west = math.floor((_AOI[0] - pad) / _WORLDPOP_PIXEL) * _WORLDPOP_PIXEL
    north = math.ceil((_AOI[3] + pad) / _WORLDPOP_PIXEL) * _WORLDPOP_PIXEL
    cols = int(math.ceil((_AOI[2] + pad - west) / _WORLDPOP_PIXEL))
    rows = int(math.ceil((north - (_AOI[1] - pad)) / _WORLDPOP_PIXEL))
    counts = np.zeros((rows, cols))
    sub = (np.arange(_SUB) + 0.5) / _SUB * _WORLDPOP_PIXEL
    for r in range(rows):
        lat0 = north - (r + 1) * _WORLDPOP_PIXEL
        lat = lat0 + sub[:, None].repeat(_SUB, 1)
        area = _footprint_km2(
            west, lat0, west + _WORLDPOP_PIXEL, lat0 + _WORLDPOP_PIXEL
        )
        for c in range(cols):
            lon = west + c * _WORLDPOP_PIXEL + sub[None, :].repeat(_SUB, 0)
            counts[r, c] = float(_density(lon, lat).mean()) * area
    return _write(
        path, counts, origin=(west, north), pixel=_WORLDPOP_PIXEL, crs="EPSG:4326"
    )


def _allocate(
    tmp_path: Path, raster: Path, dataset_id: str
) -> tuple[dict[str, float], dict[str, float], dict[str, float], Any]:
    """``(value, population share inside the region, area fraction inside it, allocation
    manifest)`` by cell, through the loader."""
    params = _canonical_params(raster, dataset_id=dataset_id)
    batch = RasterGridLoader().derive(
        _ctx(tmp_path, params), {"region": _region_upstream(box(*_AOI))}
    )
    share = {
        f.source_record_ref: f.attributes_json["analysis_region_overlap_fraction"]
        for f in batch.features
    }
    area = {
        f.source_record_ref: f.attributes_json["analysis_region_area_fraction"]
        for f in batch.features
    }
    [layer] = batch.grid_layers
    people = np.nan_to_num(layer.values).tolist()
    value = dict(
        zip((f.source_record_ref for f in batch.features), people, strict=True)
    )
    return value, share, area, batch.details_json["allocation_manifest"]


def test_two_native_products_are_allocated_by_one_method(tmp_path: Path) -> None:
    ghsl = _ghsl_like(tmp_path / "ghsl.tif")
    worldpop = _worldpop_like(tmp_path / "worldpop.tif")
    g_value, g_share, g_area, g_manifest = _allocate(tmp_path, ghsl, "ghs_pop_2023a")
    w_value, w_share, w_area, w_manifest = _allocate(
        tmp_path, worldpop, "worldpop_r2025a"
    )

    # Which path each took is the product's own grid, not a different method.
    assert g_manifest["audit"]["allocation_path"] == "aligned_block_sum"
    assert w_manifest["audit"]["allocation_path"] == "off_frame_coverage_fraction"
    assert g_manifest["audit"]["passed"] and w_manifest["audit"]["passed"]
    # Both conserve their own raster's mass: measured 4e-16 (exact block sums) and
    # 3e-10 (float32 coverage fractions).
    assert g_manifest["audit"]["relative_error"] < 1e-12
    assert w_manifest["audit"]["relative_error"] < 1e-8

    # The lattice belongs to the grid, not to the dataset: the same cells, the same ids,
    # the same share of each cell's AREA inside the region. The share of its PEOPLE
    # inside is a property of the product, measured on its own pixels: GHS-POP's 100 m
    # pixels are the cells, so there it is the area share; WorldPop's 3" pixels are
    # not, so a boundary cell's people sit where those pixels put them.
    assert set(g_value) == set(w_value)
    assert g_area == w_area
    assert g_share == g_area
    assert w_share != w_area

    # Both agree with the field's true integral over the region (what each product is
    # an estimate of), well inside what the two products' own discretisation costs.
    true_total = _true_region_total()
    g_total = sum(g_value[k] * g_share[k] for k in g_value)
    w_total = sum(w_value[k] * w_share[k] for k in w_value)
    # Measured -0.02% and -0.04%: what is left is the boundary cells' uniform share.
    assert g_total == pytest.approx(true_total, rel=0.002)
    assert w_total == pytest.approx(true_total, rel=0.002)

    # Cell by cell, on cells that hold people: a count moved between two lattices can
    # only be smoothed, and the field here is smooth.
    populated = [k for k in g_value if g_value[k] > 5.0]
    assert len(populated) > 500
    worst = max(abs(g_value[k] - w_value[k]) / g_value[k] for k in populated)
    assert worst < 0.02, f"worst cell differs by {worst:.1%}"  # measured 0.96%
    # And in aggregate they are the same population, not two that merely correlate.
    assert sum(w_value[k] for k in populated) == pytest.approx(
        sum(g_value[k] for k in populated), rel=0.001
    )


def _true_region_total() -> float:
    """The field integrated over the AOI polygon (fine midpoint quadrature in lon/lat,
    each sample weighted by its true geodesic area)."""
    n = 200
    lons = np.linspace(_AOI[0], _AOI[2], n + 1)
    lats = np.linspace(_AOI[1], _AOI[3], n + 1)
    total = 0.0
    for j in range(n):
        area = _footprint_km2(lons[0], lats[j], lons[1], lats[j + 1])
        mid_lat = (lats[j] + lats[j + 1]) / 2
        mid_lon = (lons[:-1] + lons[1:]) / 2
        total += float(_density(mid_lon, mid_lat).sum()) * area
    return total
