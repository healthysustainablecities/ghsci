"""What legacy's heat index reads besides imagery, on legacy's two grids (ADR 0019;
heat's ``legacy_open`` route): the climate zone rank, the two deprivation components
the land share, and the two population inputs: the age figures and the density.

Each function returns what ``ghsci.imagery.legacy_heat.imagery`` returns for a band: per
grid, the values at the grid's points and their mask. The rules were measured on Earth
Engine in the parity study (``lf_guhvi_x.py``, ``open_guhvi.py``). The population inputs
read whatever layer they are given: the product is the caller's.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import shapely
from rasterio.windows import Window

from ghsci.imagery import lcz
from ghsci.imagery.ee_emulation import (
    Layer,
    Points,
    file_at,
    in_memory,
    mode_pyramid,
    pyramid_factor,
    raster_at,
)
from ghsci.imagery.legacy_grid import grid_of
from ghsci.imagery.read import read_with_retry
from ghsci.spatial.geo import reproject_coordinates, reproject_many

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
_M2_PER_KM2 = 1e6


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


def deprivation(
    files: dict[str, Path], grids: dict[str, Points]
) -> dict[str, dict[str, Layer]]:
    """Each deprivation component (``files`` by its key, already verified to be the
    published file) at each grid's points, as Earth Engine reads it (``file_at``)."""
    return {key: file_at(path, grids) for key, path in files.items()}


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
    g = grid_of(cells)
    x, y = lattice.in_crs(g.crs)
    cols = np.floor((x - g.west) / g.res).astype(np.int64)
    rows = np.floor((g.north - y) / g.res).astype(np.int64)
    height, width = values.shape
    inside = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
    found = np.full(x.shape, default, np.float64)
    found[inside] = values[rows[inside], cols[inside]]
    return found


def ages(
    bands: npt.NDArray[np.float32], profile: dict[str, Any], grids: dict[str, Points]
) -> tuple[dict[str, Layer], dict[str, Layer]]:
    """Legacy's two age figures at each grid's points (``legacy:1503-1650``): each band
    read as Earth Engine reads it (``raster_at``), then the share under 5 or 65 and over
    of the total, in percent, and the children (under 15) over the working ages (15 to
    64), each over the total, times 100. ``bands`` are the four age groups and the total
    last, as ``_age_structure.age_groups`` gives them. No value where the total is not
    above 0, nor (as legacy masks it) where a figure is exactly 0; masks are 1 where a
    figure has a value."""
    total_band = bands[4]
    lacking = ~(np.isfinite(total_band))
    read = [np.where(lacking, np.nan, band).astype(np.float64) for band in bands]
    # the product the bands were cut from (``product_*``), else the bands themselves
    size = profile.get("product_size") or max(
        int(profile["width"]), int(profile["height"])
    )
    origin = profile.get("product_origin")
    crs = str(profile["crs"])

    def at(points: Points) -> list[npt.NDArray[np.float64]]:
        return [
            raster_at(
                in_memory(band),
                profile["transform"],
                crs,
                size,
                {"g": points},
                valid=np.isfinite,
                origin=origin,
            )["g"][0]
            for band in read
        ]

    def figure(value: npt.NDArray[np.float64]) -> Layer:
        value = np.where(value == 0, np.nan, value)
        return value, np.isfinite(value).astype(np.float64)

    vulnerable: dict[str, Layer] = {}
    dependency: dict[str, Layer] = {}
    for name, points in grids.items():
        under_5, school, working, old, total = at(points)
        people = np.where(total > 0, total, np.nan)
        with np.errstate(invalid="ignore", divide="ignore"):
            vulnerable[name] = figure(100 * (under_5 + old) / people)
            dependency[name] = figure(
                100 * ((under_5 + school) / people) / (working / people)
            )
    return vulnerable, dependency


def density(
    path: Path | str, grids: dict[str, Points], *, band: int = 1
) -> dict[str, Layer]:
    """Legacy's population density at each grid's points (``legacy:1491``): the
    population raster at ``path`` read as Earth Engine reads it (``file_at``), each
    pixel's people over its area in km² (geodesic, at the point, for a raster in
    degrees), so any raster of people per pixel stands for legacy's people-per-km²
    raster. ``band`` is the raster's band of people (the grid's)."""
    import rasterio

    from ghsci.roi._geometry import geodesic_area_km2

    with rasterio.open(path) as src:
        geographic, crs = src.crs.is_geographic, src.crs.to_string()
        width, height = abs(src.transform.a), abs(src.transform.e)
    found = file_at(path, grids, band=band)

    def per_km2(points: Points, layer: Layer) -> Layer:
        value, mask = layer
        if not geographic:
            return value / (width * height / _M2_PER_KM2), mask
        lon, lat = reproject_coordinates(
            points.x.ravel(),
            points.y.ravel(),
            src_crs=points.crs,
            dst_crs=crs,
        )
        area = np.array(
            [
                geodesic_area_km2(
                    shapely.box(
                        x - width / 2, y - height / 2, x + width / 2, y + height / 2
                    )
                )
                for x, y in zip(lon, lat, strict=True)
            ]
        ).reshape(value.shape)
        return value / area, mask

    return {name: per_km2(points, found[name]) for name, points in grids.items()}


def density_range(
    path: Path | str, region: Any, region_crs: str, *, band: int = 1
) -> tuple[float, float] | None:
    """The range legacy scores density on (``legacy:1892``): ``reduceRegion(minMax,
    scale)`` on one image reads it in its own projection, so over the raster's own
    pixels whose centres are in ``region`` (in ``region_crs``), as ``density``
    reads them; ``None`` as ``scorable`` says."""
    import rasterio

    from ghsci.imagery.grid import Grid
    from ghsci.imagery.legacy_heat_index import scorable
    from ghsci.spatial.geo import reproject

    with rasterio.open(path) as src:
        crs, transform = src.crs.to_string(), src.transform
    shape = reproject(region, src_crs=region_crs, dst_crs=crs)
    grid = Grid.covering(
        crs, shape.bounds, abs(transform.a), (transform.c, transform.f)
    )
    x, y = grid.centres()
    inside = shapely.contains_xy(shape, x, y)
    points = Points(x[inside], y[inside], crs, grid.res)
    value, mask = density(path, {"in": points}, band=band)["in"]
    kept = value[(mask > 0) & np.isfinite(value)]
    return scorable(float(kept.min()), float(kept.max())) if kept.size else None
