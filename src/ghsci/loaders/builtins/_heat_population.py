"""Population for the heat index, from any population layer.

The default method's age figures on its own squares (``age_figures``); the legacy
methods' age figures and population density on legacy's two grids
(``ghsci.imagery.legacy_grid.grids``), by legacy's recipes, each raster read as Earth
Engine reads it. What comes in is a population raster and the people per age group on a
raster; which product either came from is not known here, so a project that changes its
population layer changes these figures and nothing else.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import shapely

from ghsci.imagery.ee_emulation import Layer, Points, file_at, in_memory, raster_at
from ghsci.imagery.zonal import band_means
from ghsci.loaders.builtins._age_structure import rates

_M2_PER_KM2 = 1e6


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


def legacy_ages(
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
    size = max(int(profile["width"]), int(profile["height"]))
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


def legacy_density(path: Path | str, grids: dict[str, Points]) -> dict[str, Layer]:
    """Legacy's population density at each grid's points (``legacy:1491``): the
    population raster at ``path`` read as Earth Engine reads it (``file_at``), each
    pixel's people over its area in km² (geodesic, at the point, for a raster in
    degrees), so any raster of people per pixel stands for legacy's people-per-km²
    raster."""
    import rasterio
    from rasterio.crs import CRS

    from ghsci.roi._geometry import geodesic_area_km2
    from ghsci.spatial.geo import reproject_coordinates

    with rasterio.open(path) as src:
        crs: CRS = src.crs
        width, height = abs(src.transform.a), abs(src.transform.e)
    found = file_at(path, grids)

    def per_km2(points: Points, layer: Layer) -> Layer:
        value, mask = layer
        if not crs.is_geographic:
            return value / (width * height / _M2_PER_KM2), mask
        lon, lat = reproject_coordinates(
            points.x.ravel(),
            points.y.ravel(),
            src_crs=points.crs,
            dst_crs=crs.to_string(),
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
