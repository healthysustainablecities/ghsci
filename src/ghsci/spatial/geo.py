"""Shared geometry helpers (spatial core).

The general reproject is the same three lines (cached pyproj Transformer +
``shapely.ops.transform`` + a same-CRS short-circuit) in every consumer that
moves geometry between the storage CRS (EPSG:4326) and the network's metric
CRS. It lives here once so the CRS semantics can't drift between the population
/ sample / accessibility paths that must agree.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import numpy as np
import shapely
import shapely.ops


@lru_cache(maxsize=64)
def _transformer(src_crs: str, dst_crs: str) -> Any:
    """Return a (cached) pyproj Transformer for the CRS pair.

    ``Transformer.from_crs`` is expensive (PROJ pipeline construction); the
    hot loops (per-destination / per-sample-point reprojection) hit the same
    handful of CRS pairs tens of thousands of times per apply, so cache the
    Transformer per pair instead of rebuilding it per geometry."""
    from pyproj import Transformer

    return Transformer.from_crs(src_crs, dst_crs, always_xy=True)


def reproject_coordinates(
    x: Any, y: Any, *, src_crs: str, dst_crs: str
) -> tuple[np.ndarray, np.ndarray]:
    """Reproject coordinate arrays with one PROJ call, through the cached Transformer
    (the call ``GeoSeries.to_crs`` makes on a geometry array's coordinates, so the
    result has the same bits)."""
    out_x, out_y = _transformer(src_crs, dst_crs).transform(
        np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    )
    return np.asarray(out_x, dtype=np.float64), np.asarray(out_y, dtype=np.float64)


def reproject(geom: Any, *, src_crs: str, dst_crs: str) -> Any:
    """Reproject a shapely geometry from ``src_crs`` to ``dst_crs``.

    No-op (returns the input) when the two CRS strings are equal. Cheap to
    call repeatedly — the Transformer is cached per CRS pair."""
    if src_crs == dst_crs:
        return geom
    return shapely.ops.transform(_transformer(src_crs, dst_crs).transform, geom)


def reproject_many(geometries: Any, *, src_crs: str, dst_crs: str) -> np.ndarray:
    """Reproject a geometry array with one PROJ call over its coordinate buffer.

    ``shapely.ops.transform`` recursively crosses the Python boundary once per
    geometry.  At metro scale that overhead dominates otherwise cheap CRS math.
    Shapely 2's coordinate-array API lets PROJ transform every coordinate in a
    single vectorized operation while preserving geometry order and structure.
    """
    result = np.asarray(geometries, dtype=object)
    if src_crs == dst_crs or result.size == 0:
        return result
    result = result.copy()
    # Preserve Z as an ordinate, not a vertical-datum conversion. Supplying
    # NaN Z for 2D members lets set_coordinates retain mixed 2D/3D arrays.
    coordinates = shapely.get_coordinates(result, include_z=True)
    if coordinates.size == 0:
        return result
    x, y = _transformer(src_crs, dst_crs).transform(
        coordinates[:, 0], coordinates[:, 1]
    )
    transformed = np.column_stack((x, y, coordinates[:, 2]))
    return shapely.set_coordinates(result, transformed)
