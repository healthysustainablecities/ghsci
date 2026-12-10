"""Population for the heat index, on any squares, from any population layer.

Both heat methods read population here. The default method asks on its own lattice, the
legacy method on legacy's two grids (``ghsci.imagery.legacy_grid.grids``). What comes in
is already a population layer's output: the people in each of the project's cells, and
the people per age group on a raster. Which product either came from is not known here,
so a project that changes its population layer changes these figures and nothing else.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import numpy.typing as npt
import shapely

from ghsci.imagery.ee_emulation import Layer, Points
from ghsci.imagery.zonal import band_means
from ghsci.loaders.builtins._age_structure import rates
from ghsci.spatial.geo import reproject_many

_M2_PER_KM2 = 1e6


def people_in(
    population: npt.NDArray[np.float64], cells: Any, squares: Any
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Per square: the people in it, each cell's ``population`` split over the squares
    by the share of the cell's area in each, and the m² of it that cells cover. Cells
    and squares are in one metric CRS, and cells do not overlap."""
    squares = np.asarray(squares, dtype=object)
    people, covered = np.zeros(len(squares)), np.zeros(len(squares))
    if len(cells):
        cells = np.asarray(cells, dtype=object)
        square_at, cell_at = shapely.STRtree(cells).query(
            squares, predicate="intersects"
        )
        shared = shapely.area(shapely.intersection(squares[square_at], cells[cell_at]))
        share = np.minimum(shared / shapely.area(cells[cell_at]), 1.0)
        np.add.at(people, square_at, np.asarray(population)[cell_at] * share)
        np.add.at(covered, square_at, shared)
    return people, covered


def density_on(
    population: npt.NDArray[np.float64],
    geometries: Any,
    grids: dict[str, Points],
    metric_crs: str,
) -> dict[str, Layer]:
    """Per grid, the people per km² at each point: the people in the point's square
    over the area of it the project's cells cover, so a square the population layer
    only partly reaches is not thinned. No value where no cell touches the square.

    ``geometries`` are the project's cells (EPSG:4326) and ``population`` their people,
    in the same order. Areas are taken in ``metric_crs``.
    """
    cells = reproject_many(geometries, src_crs="EPSG:4326", dst_crs=metric_crs)

    def on(points: Points) -> Layer:
        squares = reproject_many(
            points.squares().ravel(), src_crs=points.crs, dst_crs=metric_crs
        )
        people, covered = people_in(population, cells, squares)
        reached = covered > 0
        density = np.full(len(squares), np.nan)
        density[reached] = people[reached] / (covered[reached] / _M2_PER_KM2)
        return density.reshape(points.x.shape), reached.astype(np.float64).reshape(
            points.x.shape
        )

    return {name: on(points) for name, points in grids.items()}


def age_figures(
    bands: npt.NDArray[np.float32],
    profile: dict[str, Any],
    squares: Any,
    crs: str,
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """Per square (in ``crs``): the share of people under 5 or 65 and over, in percent,
    and the children per 100 people of working age. NaN where nobody lives. ``bands``
    and ``profile`` are the four age groups as ``_age_structure.age_groups`` gives
    them."""
    return rates(band_means(bands, profile, list(squares), geometry_crs=crs))


def age_on(
    bands: npt.NDArray[np.float32], profile: dict[str, Any], grids: dict[str, Points]
) -> tuple[dict[str, Layer], dict[str, Layer]]:
    """``age_figures`` at each grid's points: the vulnerable share and the child
    dependency ratio, each with a mask of 1 where it has a value."""
    vulnerable: dict[str, Layer] = {}
    dependency: dict[str, Layer] = {}
    for name, points in grids.items():
        figures = age_figures(bands, profile, points.squares().ravel(), points.crs)
        for layers, figure in zip((vulnerable, dependency), figures, strict=True):
            values = figure.reshape(points.x.shape)
            layers[name] = values, np.isfinite(values).astype(np.float64)
    return vulnerable, dependency
