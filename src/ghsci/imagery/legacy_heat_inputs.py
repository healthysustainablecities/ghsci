"""What legacy's heat index reads besides imagery, on legacy's two grids (ADR 0019;
heat's ``legacy_open`` route): the climate zone rank, the two deprivation components
and the land share.

Each function returns what ``ghsci.imagery.legacy_heat.imagery`` returns for a band: per
grid, the values at the grid's points and their mask. The rules were measured on Earth
Engine in the parity study (``lf_guhvi_x.py``, ``open_guhvi.py``). Population is not
here: it comes from the project's own population layer
(``ghsci.loaders.builtins._heat_population``).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import rasterio
import shapely
from rasterio.windows import Window

from ghsci.imagery import lcz
from ghsci.imagery.ee_emulation import Layer, Points, mode_pyramid, pyramid_factor
from ghsci.imagery.read import read_with_retry
from ghsci.spatial.geo import reproject_many

#: Earth Engine holds the climate zone map as six tiles of 60 degrees, and each tile's
#: pyramid is counted from the tile's own west edge (its projection, as queried).
EE_LCZ_ORIGINS = {
    -180: -180.00082337073326,
    -120: -120.00054891382217,
    -60: -60.000274456911086,
    0: 0.0,
    60: 59.99937614162696,
    120: 119.99965059853804,
}
EE_LCZ_NORTH = 81.31819446435145
LCZ_PIXEL = 0.0008983152841195215
#: The map has no size that caps its pyramid at a city's scale.
_UNCAPPED = 10**9


def origin_of(region_lon: float) -> tuple[float, float]:
    """The west and north edges Earth Engine counts the zone map's blocks from, for a
    region at ``region_lon``. The last tile holds 180 degrees."""
    return EE_LCZ_ORIGINS[min(math.floor(region_lon / 60) * 60, 120)], EE_LCZ_NORTH


def zone_rank(
    grids: dict[str, Points], region_lon: float, *, href: str = lcz.URL
) -> dict[str, Layer]:
    """Per grid, the heat rank (1 to 17) of the climate zone Earth Engine's mode
    pyramid gives at each point, each grid at the level its pixel size picks."""
    west, north = origin = origin_of(region_lon)

    def on(points: Points) -> Layer:
        factor = pyramid_factor(LCZ_PIXEL, _UNCAPPED, "EPSG:4326", points)

        def level(src: Any) -> Layer:
            # the published file starts a whole number of pixels from the origin
            dc = round((west - src.transform.c) / LCZ_PIXEL)
            dr = round((src.transform.f - north) / LCZ_PIXEL)

            def read(window: Window) -> Any:
                moved = Window(
                    window.col_off + dc,
                    window.row_off + dr,
                    window.width,
                    window.height,
                )
                return src.read(1, window=moved, boundless=True, fill_value=0)

            return mode_pyramid(read, origin, LCZ_PIXEL, factor, points, "EPSG:4326")

        zone, mask = read_with_retry(href, level)
        return lcz.RANK[np.nan_to_num(zone).astype(np.int64)], mask

    return {name: on(points) for name, points in grids.items()}


def nearest(path: Path | str, grids: dict[str, Points]) -> dict[str, Layer]:
    """Per grid, the pixel of the file ``path`` each point falls in. No value where the
    file has none, by its own mask, or where the point is outside it."""
    found: dict[str, Layer] = {}
    with rasterio.open(path) as src:
        t = src.transform
        for name, points in grids.items():
            x, y = points.in_crs(src.crs.to_string())
            rows = np.floor((y - t.f) / t.e).astype(np.int64)
            cols = np.floor((x - t.c) / t.a).astype(np.int64)
            inside = (
                (rows >= 0) & (rows < src.height) & (cols >= 0) & (cols < src.width)
            )
            values = np.full(x.shape, np.nan)
            if inside.any():
                r0, c0 = int(rows[inside].min()), int(cols[inside].min())
                window = Window(
                    c0,
                    r0,
                    int(cols[inside].max()) - c0 + 1,
                    int(rows[inside].max()) - r0 + 1,
                )
                pixels = src.read(1, window=window, masked=True)
                values[inside] = pixels.astype(np.float64).filled(np.nan)[
                    rows[inside] - r0, cols[inside] - c0
                ]
            found[name] = values, np.isfinite(values).astype(np.float64)
    return found


def deprivation(
    files: dict[str, Path], grids: dict[str, Points]
) -> dict[str, dict[str, Layer]]:
    """Each deprivation component (``files`` by its key, already verified to be the
    published file) at each grid's points, by ``nearest``."""
    return {key: nearest(path, grids) for key, path in files.items()}


def land_share(
    water: Path | str, cells: Points, region: Any, simplified: Any
) -> npt.NDArray[np.float64]:
    """Per cell, the percentage of its square that is land: 100 minus what the water
    polygons that intersect ``simplified`` cover. A cell that does not touch ``region``
    is not one of legacy's and counts as all land. ``region`` and ``simplified`` are in
    the cells' CRS; ``water`` is OpenStreetMap's water polygons in EPSG:4326, and only
    those over the region are read."""
    import geopandas as gpd

    in_degrees = reproject_many([simplified], src_crs=cells.crs, dst_crs="EPSG:4326")[0]
    polygons = gpd.read_file(water, bbox=in_degrees.bounds).geometry.to_numpy()
    touching = polygons[shapely.intersects(polygons, in_degrees)]
    squares = cells.squares()
    if not len(touching):
        return np.full(squares.shape, 100.0)
    sea = shapely.union_all(
        reproject_many(touching, src_crs="EPSG:4326", dst_crs=cells.crs)
    )
    under = shapely.area(shapely.intersection(squares, sea)) / shapely.area(squares)
    return np.where(shapely.intersects(squares, region), 100.0 - under * 100.0, 100.0)


def on_lattice(
    values: npt.NDArray[np.float64], cells: Points, lattice: Points, default: float
) -> npt.NDArray[np.float64]:
    """Each lattice point takes the value of the cell its centre falls in, ``default``
    outside every cell. ``values`` is on ``cells``, a whole grid, rows from the north."""
    x, y = lattice.in_crs(cells.crs)
    cols = np.floor((x - (cells.x.min() - cells.res / 2)) / cells.res).astype(np.int64)
    rows = np.floor((cells.y.max() + cells.res / 2 - y) / cells.res).astype(np.int64)
    height, width = values.shape
    inside = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
    found = np.full(x.shape, default, np.float64)
    found[inside] = values[rows[inside], cols[inside]]
    return found
