"""How much of a grid cell lies inside the study region, measured as legacy GHSCI measures it.

Legacy keeps a grid cell in its summaries when at least 10 % of the cell lies inside the
study region, a ratio of PLANAR areas in the project's metric CRS (``_12_aggregation``:
``SUM(ST_Area(ST_Intersection(cell, region))) / ST_Area(cell) >= 0.1``). The loader's own
``analysis_region_area_fraction`` is a geodesic ratio on the WGS84 ellipsoid; it differs from
the planar one by up to 0.002 in Las Palmas, and in another projection the same cell reads up
to 0.002 apart again, so neither can say which side of 10 % a border cell is on. This
module measures the planar ratio, in the CRS the grid was built in, for the cells the
methodology asks it of (``grid_cell_min_inside``), and stamps it as
``analysis_region_planar_fraction``.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
import shapely

from ghsci.spatial.geo import reproject_many

PLANAR_FRACTION_ATTRIBUTE = "analysis_region_planar_fraction"
"""``attributes_json`` key: the share of the cell's planar area, in the CRS the grid was
built in, that lies inside the unbuffered analysis region (0.0-1.0)."""

_AREA_FRACTION_ATTRIBUTE = "analysis_region_area_fraction"


def planar_fractions(
    cells_wkb: Sequence[bytes],
    area_fractions: Sequence[float],
    analysis_polygon_4326: Any,
    crs: str,
) -> np.ndarray:
    """The planar share of each cell inside the region, in ``crs``.

    ``area_fractions`` are the cells' geodesic shares, which already say which cells are
    wholly inside (1) and which do not touch the region (0): only the cells in between are
    cut by the boundary and need the planar intersection. The cells and the region are
    stored in EPSG:4326 and reprojected vertex by vertex, which is how legacy's own
    geometries were made.
    """
    shares = np.asarray(area_fractions, dtype=np.float64)
    out = np.where(shares >= 1.0, 1.0, 0.0)
    boundary = np.flatnonzero((shares > 0.0) & (shares < 1.0))
    if boundary.size == 0:
        return out
    region = reproject_many(
        [shapely.make_valid(analysis_polygon_4326)], src_crs="EPSG:4326", dst_crs=crs
    )[0]
    shapely.prepare(region)
    cells = reproject_many(
        shapely.from_wkb([bytes(cells_wkb[int(i)]) for i in boundary]),
        src_crs="EPSG:4326",
        dst_crs=crs,
    )
    out[boundary] = shapely.area(shapely.intersection(cells, region)) / shapely.area(
        cells
    )
    return out


def stamp_planar_fractions(
    attributes_json: Sequence[dict[str, Any]],
    cells_wkb: Sequence[bytes],
    analysis_polygon_4326: Any,
    crs: str,
) -> None:
    """Add ``analysis_region_planar_fraction`` to every cell's attributes, in place."""
    shares = [attrs[_AREA_FRACTION_ATTRIBUTE] for attrs in attributes_json]
    planar = planar_fractions(cells_wkb, shares, analysis_polygon_4326, crs)
    for attrs, value in zip(attributes_json, planar, strict=True):
        attrs[PLANAR_FRACTION_ATTRIBUTE] = float(value)


def lattice_cell_area_km2(cell_size_m: tuple[float, float]) -> float:
    """The planar area of a lattice cell, in km²: ``w * h / 10^6``, which is legacy's
    ``ST_Area(geom) / 10^6`` for a ``w`` by ``h`` metre box (10,000 m² is exact, and so is
    its division by a million to the nearest double of 0.01)."""
    width, height = cell_size_m
    return abs(width * height) / 1_000_000.0


__all__ = [
    "PLANAR_FRACTION_ATTRIBUTE",
    "lattice_cell_area_km2",
    "planar_fractions",
    "stamp_planar_fractions",
]
