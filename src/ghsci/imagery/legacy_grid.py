"""Legacy's two output grids (ADR 0019), shared by every heat stage under the legacy
methods: 1 km cells on multiples of 1 km in the project's CRS, over the buffered region,
which legacy's tables hold; and a lattice of a thousandth of an equatorial
degree-kilometre in EPSG:4326, over the region, which sets each input's range and the
quintiles. 100 m for a region under ``MIN_AREA_KM2``. A layer on them is one GeoTIFF per
grid (``write_grids``, ``read_grids``).

Kept apart from the scene readers (``ghsci.imagery.legacy_heat``): the index loader
depends on the grids, not on how a composite was read.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from ghsci.imagery.ee_emulation import Layer, Points
from ghsci.imagery.grid import Grid
from ghsci.imagery.layers import Layer as LayerFile
from ghsci.spatial.geo import reproject

#: One pixel of legacy's lattice: 1 km of an equatorial degree.
DEGREE_KM = 1000 / 111319.49079327357
#: Legacy's grid: 1 km, or 100 m for a region under ``MIN_AREA_KM2`` (``legacy:871-890``).
_CELL_M = 1000.0
_FINE_CELL_M = 100.0

#: The range the method was measured in (the parity study's seven cities, 2025).
MIN_AREA_KM2 = 25.0
NORTHERNMOST_DEG = 59.6
FIRST_YEAR = 2025
#: Legacy's configured study buffer (``legacy:236-246``).
STUDY_BUFFER_M = 1600.0
_ZONE_TILE_DEG = 60


def unmeasured(
    region: Any, area_km2: float, year: int, buffer_m: float | None = STUDY_BUFFER_M
) -> str | None:
    """Why the legacy replica was not checked against legacy for ``region``
    (EPSG:4326), its area, the season's ``year`` and the region's buffer, as a sentence
    naming every case that applies, for the run's details; ``None`` inside what the
    study covered. Never a refusal: the run goes on and says so."""
    west, _, east, north = region.bounds
    cases = [
        case
        for case, applies in (
            ("a region buffer other than 1,600 m", buffer_m != STUDY_BUFFER_M),
            (
                "a region under 25 km², where legacy works on a 100 m grid",
                area_km2 < MIN_AREA_KM2,
            ),
            (
                "a region north of 59.6° N, past the northernmost reference city",
                north > NORTHERNMOST_DEG,
            ),
            ("a year before 2025", year < FIRST_YEAR),
            (
                "a region across a multiple of 60° of longitude, where two tiles of "
                "the climate zone map meet",
                math.floor(west / _ZONE_TILE_DEG) != math.floor(east / _ZONE_TILE_DEG),
            ),
        )
        if applies
    ]
    if not cases:
        return None
    return (
        "The legacy replica of the heat index was not checked against legacy for "
        f"{'; '.join(cases)}."
    )


def _centres(
    bounds: tuple[float, float, float, float], res: float
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """The centres of the pixels of ``res`` on multiples of ``res`` that cover
    ``bounds``, north first."""
    west, south, east, north = bounds
    x = np.arange(np.floor(west / res), np.ceil(east / res)) * res + res / 2
    y = np.arange(np.ceil(north / res), np.floor(south / res), -1) * res - res / 2
    return np.meshgrid(x, y)


def scale_m(region_metric: Any) -> float:
    """Legacy's grid side for ``region_metric`` (in the project's metric CRS, whose
    planar area legacy measures): 100 m under ``MIN_AREA_KM2``, else 1 km."""
    return _FINE_CELL_M if region_metric.area / 1e6 < MIN_AREA_KM2 else _CELL_M


def grids(
    region: Any, buffer: Any, crs: str, scale_m: float = _CELL_M
) -> dict[str, Points]:
    """Legacy's two output grids for a ``region`` and its ``buffer`` (both in ``crs``,
    the project's metric CRS): ``cells``, squares of ``scale_m`` on its multiples, and
    ``lattice``, Earth Engine's default grid at that scale (``scale_m`` of an
    equatorial degree)."""
    step = DEGREE_KM * scale_m / _CELL_M
    west, south, east, north = reproject(
        region, src_crs=crs, dst_crs="EPSG:4326"
    ).bounds
    around = (west - step, south - step, east + step, north + step)
    return {
        "cells": Points(*_centres(buffer.bounds, scale_m), crs, scale_m),
        "lattice": Points(*_centres(around, step), "EPSG:4326", step),
    }


def raster_grid(points: Points) -> Grid:
    """The raster grid whose pixel centres are ``points``."""
    half = points.res / 2
    return Grid(
        crs=points.crs,
        west=float(points.x[0, 0] - half),
        north=float(points.y[0, 0] + half),
        res=points.res,
        width=points.x.shape[1],
        height=points.x.shape[0],
    )


def write_grids(
    layers: dict[str, dict[str, Layer]], grids: dict[str, Points], dest: Path
) -> list[str]:
    """``layers`` as one GeoTIFF per grid in ``dest`` (``cells.tif``,
    ``lattice.tif``): each layer's values, NaN where there is none, then its mask, as
    float64 bands. Returns the bands' names, in file order."""
    import rasterio

    bands = [band for key in layers for band in (key, f"{key}_mask")]
    for name, points in grids.items():
        grid = raster_grid(points)
        with rasterio.open(
            dest / f"{name}.tif", "w", **grid.profile(len(bands), "float64", None)
        ) as out:
            for index, key in enumerate(layers):
                values, mask = layers[key][name]
                out.write(values, 2 * index + 1)
                out.write(mask, 2 * index + 2)
    return bands


def read_grids(
    layer: LayerFile, grids: tuple[str, ...] = ("cells", "lattice")
) -> dict[str, dict[str, Layer]]:
    """What :func:`write_grids` wrote, back from the stored ``layer``."""
    return read_files(list(layer.meta["bands"]), {n: layer.file(n) for n in grids})


def read_files(bands: list[str], files: dict[str, Path]) -> dict[str, dict[str, Layer]]:
    """What :func:`write_grids` wrote as ``bands``, from each grid's file."""
    import rasterio

    keys = [band for band in bands if not band.endswith("_mask")]
    found: dict[str, dict[str, Layer]] = {key: {} for key in keys}
    for name, path in files.items():
        with rasterio.open(path) as src:
            for key in keys:
                found[key][name] = (
                    src.read(bands.index(key) + 1).astype(np.float64),
                    src.read(bands.index(f"{key}_mask") + 1).astype(np.float64),
                )
    return found


__all__ = [
    "DEGREE_KM",
    "FIRST_YEAR",
    "MIN_AREA_KM2",
    "NORTHERNMOST_DEG",
    "STUDY_BUFFER_M",
    "grids",
    "raster_grid",
    "read_files",
    "read_grids",
    "scale_m",
    "unmeasured",
    "write_grids",
]
