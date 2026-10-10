"""A grid cell's exact box, when the grid loader stamped one.

``RasterGridLoader`` stamps ``cell_bounds_m`` (``[minx, miny, maxx, maxy]``) and
``cell_bounds_crs`` on each cell under a methodology whose ``cell_bounds`` is ``"lattice"``:
the cell's own corners in the CRS the grid was built in, ``c + col * a`` and ``f + row * e``
of the raster's transform, which is what GDAL writes for a pixel and so legacy GHSCI's
polygon bit for bit. Placing a node, an intersection or a sample point in a cell against it
agrees with legacy's ``ST_Intersects`` and ``ST_Contains``; against the stored EPSG:4326
footprint reprojected back, an edge has moved by the projection's round trip (about 1.4 mm in
EPSG:5635) and a point within that of an edge lands in the neighbour.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
import pyproj
import shapely

BOUNDS_ATTRIBUTE = "cell_bounds_m"
BOUNDS_CRS_ATTRIBUTE = "cell_bounds_crs"


def exact_cell_polygons(
    attributes: Sequence[dict[str, Any] | None], target_crs: str
) -> np.ndarray | None:
    """The cells as boxes in ``target_crs``, or ``None`` when any cell has no stamped
    box, or its box is in another CRS (the caller then falls back to the footprints)."""
    rows = [a or {} for a in attributes]
    bounds = [a.get(BOUNDS_ATTRIBUTE) for a in rows]
    crs = {a.get(BOUNDS_CRS_ATTRIBUTE) for a in rows}
    if not bounds or any(b is None for b in bounds) or len(crs) != 1 or None in crs:
        return None
    if pyproj.CRS.from_user_input(next(iter(crs))) != pyproj.CRS.from_user_input(
        target_crs
    ):
        return None
    box = np.asarray(bounds, dtype=np.float64)
    return shapely.box(box[:, 0], box[:, 1], box[:, 2], box[:, 3])


__all__ = ["BOUNDS_ATTRIBUTE", "BOUNDS_CRS_ATTRIBUTE", "exact_cell_polygons"]
