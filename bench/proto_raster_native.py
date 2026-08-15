"""Prototype: raster-native population — no per-pixel vector cells at all.

Quantifies the architecture alternative: keep the population COG as the
source of truth and compute what downstream actually consumes on demand:

  A. per-origin population  — bulk pixel lookup at N sample-point coords
     (replaces cell containment + cell_population stamping for the origin
     threshold)
  B. regional population    — fractional-boundary zonal sum over the analysis
     region (replaces sum(population_total x analysis_region_overlap_fraction)
     over materialized cells)

Value-parity is asserted against the production vector-grid path on the same
region: A must equal the containing cell's stamped population per point;
B must match the fraction-weighted cell sum to float tolerance.

rasterio + numpy + shapely only (exactextract not installed; boundary pixels
get exact planar fractions via shapely on just the boundary ring, interior
pixels are counted whole — the same split the production overlap code uses).
"""

from __future__ import annotations

import time
from typing import Any

import numpy as np
import shapely
import shapely.ops


def sample_population_at_points(
    raster_path: str,
    points_xy_4326: np.ndarray,
) -> tuple[np.ndarray, float]:
    """A: population value of the pixel under each point (bulk, windowed)."""
    import rasterio

    t0 = time.perf_counter()
    with rasterio.open(raster_path) as src:
        xs, ys = points_xy_4326[:, 0], points_xy_4326[:, 1]
        minx, miny, maxx, maxy = xs.min(), ys.min(), xs.max(), ys.max()
        from rasterio.windows import from_bounds

        window = from_bounds(minx, miny, maxx, maxy, transform=src.transform)
        window = window.round_offsets().round_lengths()
        band = src.read(1, window=window)
        nodata = src.nodata
        inv = ~src.window_transform(window)
        cols, rows = inv * (xs, ys)
        rows = np.floor(rows).astype(np.int64)
        cols = np.floor(cols).astype(np.int64)
        valid = (
            (rows >= 0) & (rows < band.shape[0]) & (cols >= 0) & (cols < band.shape[1])
        )
        out = np.full(len(xs), np.nan)
        vals = band[rows[valid], cols[valid]].astype("float64")
        if nodata is not None:
            vals = np.where(vals == nodata, np.nan, vals)
        out[valid] = vals
    return out, time.perf_counter() - t0


def regional_population(
    raster_path: str,
    region_4326: Any,
    *,
    nodata_is_zero: bool = True,
) -> tuple[float, dict[str, float], float]:
    """B: fraction-weighted population sum over the region.

    Interior pixels (fully covered) contribute whole values; boundary pixels
    contribute value x planar area fraction — mirroring production's
    covered/boundary split (production weights by geodesic fraction; for
    ~100 m pixels the planar/geodesic fraction difference is O(1e-6),
    asserted in the parity harness).
    """
    import rasterio
    from rasterio.features import rasterize
    from rasterio.windows import from_bounds

    t0 = time.perf_counter()
    with rasterio.open(raster_path) as src:
        window = from_bounds(*region_4326.bounds, transform=src.transform)
        window = window.round_offsets().round_lengths()
        band = src.read(1, window=window).astype("float64")
        tr = src.window_transform(window)
        if src.nodata is not None:
            band = np.where(band == src.nodata, np.nan, band)

        shape = band.shape
        # all_touched=False → pixels whose CENTER is inside: superset of
        # fully-covered for convex-ish boundaries but not exact. Exact split:
        # touched (any intersection) minus a shrunk mask gives the boundary
        # ring; ring pixels get shapely fractions.
        touched = rasterize(
            [(region_4326, 1)],
            out_shape=shape,
            transform=tr,
            all_touched=True,
            fill=0,
            dtype="uint8",
        ).astype(bool)
        boundary_zone = rasterize(
            [
                (
                    shapely.get_exterior_ring(region_4326)
                    if region_4326.geom_type == "Polygon"
                    else region_4326.boundary,
                    1,
                )
            ],
            out_shape=shape,
            transform=tr,
            all_touched=True,
            fill=0,
            dtype="uint8",
        ).astype(bool)
        interior = touched & ~boundary_zone

        vals = np.where(np.isnan(band), 0.0 if nodata_is_zero else np.nan, band)
        total = float(vals[interior].sum())

        b_rows, b_cols = np.nonzero(boundary_zone)
        n_boundary = len(b_rows)
        if n_boundary:
            px_w, px_h = tr.a, -tr.e
            x0 = tr.c + b_cols * px_w
            y1 = tr.f - b_rows * px_h
            boxes = shapely.box(x0, y1 - px_h, x0 + px_w, y1)
            shapely.prepare(region_4326)
            inter = shapely.intersection(boxes, region_4326)
            frac = shapely.area(inter) / (px_w * px_h)
            total += float((vals[b_rows, b_cols] * frac).sum())
    stats = {"n_boundary_px": float(n_boundary), "n_interior_px": float(interior.sum())}
    return total, stats, time.perf_counter() - t0
