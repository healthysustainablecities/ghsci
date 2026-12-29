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
from rasterio.windows import Window, intersect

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
    path: Path | str,
    grids: dict[str, Points],
    *,
    nodata_is_nobody: bool,
    band: int = 1,
) -> dict[str, Layer]:
    """People per km² in each grid's squares, from the raster of people per pixel at
    ``path``: the people inside a square, a pixel it cuts giving its share, over the
    square's area. So the raster's resolution does not decide the density, and a fine
    one stands for legacy's 1 km ``POPD`` (``legacy:1491``).

    ``nodata_is_nobody`` is what the product's NoData means: nobody lives there, or, if
    not, unknown, which leaves both the people and the area; past the raster's edges
    is always unknown. The mask is the share of the square that is known. ``band`` is
    the raster's band of people (the grid's)."""
    import rasterio

    with rasterio.open(path) as src:
        return {
            name: _density_on(src, points, nodata_is_nobody, band)
            for name, points in grids.items()
        }


def _density_on(src: Any, points: Points, nodata_is_nobody: bool, band: int) -> Layer:
    """``density`` on one grid, from the open raster ``src``."""
    from ghsci.imagery.zonal import band_means
    from ghsci.roi._geometry import geodesic_area_km2

    crs, shape = src.crs.to_string(), points.x.shape
    squares = points.squares().ravel()
    on_raster = reproject_many(squares, src_crs=points.crs, dst_crs=crs)
    whole = Window(0, 0, src.width, src.height)
    window = src.window(*shapely.total_bounds(on_raster))
    if not intersect(window, whole):
        return np.full(shape, np.nan), np.zeros(shape)
    window = window.round_offsets().round_lengths(op="ceil", pixel_precision=0)
    window = Window(
        window.col_off, window.row_off, window.width + 1, window.height + 1
    ).intersection(whole)
    people = src.read(band, window=window, masked=True).astype(np.float64)
    people = np.ma.masked_invalid(people).filled(0.0 if nodata_is_nobody else np.nan)
    profile = {
        "driver": "GTiff",
        "width": people.shape[1],
        "height": people.shape[0],
        "dtype": "float64",
        "crs": src.crs,
        "transform": src.window_transform(window),
    }
    found = band_means(
        people[np.newaxis],
        profile,
        list(on_raster),
        op=("sum", "count"),
        geometry_crs=crs,
    )
    pixel = abs(src.transform.a * src.transform.e)
    known = np.clip(found[:, 1] * pixel / shapely.area(on_raster), 0.0, 1.0)
    on_globe = reproject_many(squares, src_crs=points.crs, dst_crs="EPSG:4326")
    area = known * np.array([geodesic_area_km2(square) for square in on_globe])
    value = np.where(known > 0, found[:, 0] / np.where(known > 0, area, 1.0), np.nan)
    return value.reshape(shape), known.reshape(shape)
