from __future__ import annotations

from typing import Any, Optional, Tuple

import numpy as np
import xarray as xr
from shapely import get_coordinates


def _normalize_points_to_xy(
    points: Any, *, geometry_column: str = "geometry"
) -> Tuple[np.ndarray, np.ndarray, Optional[Any]]:
    if isinstance(points, (tuple, list)) and len(points) == 2:
        return np.asarray(points[0]), np.asarray(points[1]), None
    if isinstance(points, np.ndarray):
        if points.ndim == 2 and points.shape[1] == 2:
            return points[:, 0], points[:, 1], None
        raise ValueError("NumPy input must be shape (N,2) or a (xs, ys) tuple")
    g = getattr(points, geometry_column, None)
    if g is not None:
        coords = get_coordinates(g.values)
        return coords[:, 0], coords[:, 1], getattr(points, "crs", None)
    if hasattr(points, "__getitem__"):
        try:
            return (
                np.asarray(points["x"].to_numpy()),
                np.asarray(points["y"].to_numpy()),
                getattr(points, "crs", None),
            )
        except Exception:
            pass
    raise TypeError(
        "Unsupported points input. Provide (xs, ys), (N,2) numpy, GeoDataFrame, or DataFrame with x/y."
    )


def rasterize_points_to_counts(
    da: xr.DataArray,
    points: Any,
    *,
    crs: Optional[Any] = None,
    geometry_column: str = "geometry",
    mask_nodata: bool = False,
    nodata_fill: int | float | None = 0,
    dtype: str = "uint32",
) -> xr.DataArray:
    if da.ndim != 2 or da.rio.crs is None:
        raise ValueError("Need 2D DataArray with CRS")

    xs, ys, points_crs = _normalize_points_to_xy(
        points, geometry_column=geometry_column
    )
    da_crs = da.rio.crs
    check_crs = points_crs or crs
    if check_crs is not None and check_crs != da_crs:
        raise ValueError(
            f"CRS mismatch: {da_crs} ≠ {check_crs} (points must be pre-reprojected)"
        )

    return rasterize_points_to_counts_from_xy(
        da,
        xs,
        ys,
        mask_nodata=mask_nodata,
        nodata_fill=nodata_fill,
        dtype=dtype,
    )


def rasterize_points_to_counts_from_xy(
    da: xr.DataArray,
    xs: np.ndarray,
    ys: np.ndarray,
    *,
    mask_nodata: bool = False,
    nodata_fill: int | float | None = 0,
    dtype: str = "uint32",
) -> xr.DataArray:
    y_dim, x_dim = da.rio.y_dim, da.rio.x_dim
    height, width = da.sizes[y_dim], da.sizes[x_dim]

    x_coords = da.coords[x_dim].to_numpy()
    y_coords = da.coords[y_dim].to_numpy()

    flat_size: int = int(height) * int(width)
    if (
        (height <= np.iinfo(np.int16).max)
        and (width <= np.iinfo(np.int16).max)
        and (flat_size <= np.iinfo(np.int32).max)
    ):
        index_dtype = np.int16
    elif flat_size <= np.iinfo(np.int32).max:
        index_dtype = np.int32
    else:
        index_dtype = np.int64

    x_step = float(
        da.attrs.get(
            "x_step", (x_coords[1] - x_coords[0]) if len(x_coords) > 1 else 1.0
        )
    )
    y_step = float(
        da.attrs.get(
            "y_step", (y_coords[1] - y_coords[0]) if len(y_coords) > 1 else 1.0
        )
    )
    origin = str(da.attrs.get("origin", "corner")).lower()

    x_inc = x_coords[-1] > x_coords[0]
    y_inc = y_coords[-1] > y_coords[0]
    ax, ay = abs(x_step), abs(y_step)

    if origin == "center":
        x_edge0 = x_coords[0] - (ax / 2 if x_inc else -ax / 2)
        y_edge0 = y_coords[0] - (ay / 2 if y_inc else -ay / 2)
    else:
        x_edge0 = x_coords[0]
        y_edge0 = y_coords[0]

    bminx, bminy, bmaxx, bmaxy = da.rio.bounds()
    minx, maxx = (min(bminx, bmaxx), max(bminx, bmaxx))
    miny, maxy = (min(bminy, bmaxy), max(bminy, bmaxy))

    finite = np.isfinite(xs) & np.isfinite(ys)
    if not finite.all():
        xs = xs[finite]
        ys = ys[finite]
    in_bbox = (xs >= minx) & (xs < maxx) & (ys >= miny) & (ys < maxy)
    if not in_bbox.any():
        raise ValueError(
            "No spatial overlap between raster extent and point geometries."
        )
    xs = xs[in_bbox]
    ys = ys[in_bbox]

    if x_inc:
        cols = np.floor((xs - x_edge0) / ax).astype(index_dtype, copy=False)
    else:
        cols = np.floor((x_edge0 - xs) / ax).astype(index_dtype, copy=False)

    if y_inc:
        rows = np.floor((ys - y_edge0) / ay).astype(index_dtype, copy=False)
    else:
        rows = np.floor((y_edge0 - ys) / ay).astype(index_dtype, copy=False)

    inside = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)

    if not inside.any():
        counts = np.zeros((height, width), dtype=dtype)
    else:
        flat = (rows[inside].astype(np.int64) * int(width)) + cols[inside].astype(
            np.int64
        )
        counts = (
            np.bincount(flat, minlength=height * width)
            .reshape((height, width))
            .astype(dtype, copy=False)
        )

    out = xr.DataArray(
        counts,
        dims=(y_dim, x_dim),
        coords={y_dim: da.coords[y_dim], x_dim: da.coords[x_dim]},
        name="point_count",
        attrs=getattr(da, "attrs", {}),
    ).rio.write_crs(da.rio.crs, inplace=False)

    if mask_nodata:
        nd = da.rio.nodata
        mask = (da != nd) if nd is not None else da.notnull()
        out = out.where(mask, other=nodata_fill)

    return out
