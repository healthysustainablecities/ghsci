"""Legacy's two output grids (ADR 0019), shared by every heat stage under the legacy
methods: 1 km cells on multiples of 1 km in the project's CRS, over the buffered region,
which legacy's tables hold; and a lattice of a thousandth of an equatorial
degree-kilometre in EPSG:4326, over the region, which sets each input's range and the
quintiles. 100 m for a region under ``MIN_AREA_KM2``. A layer on them is one GeoTIFF per
grid (``write_grids``, ``read_files``).

Kept apart from the scene readers (``ghsci.imagery.legacy_heat``): the index loader
depends on the grids, not on how a composite was read.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from ghsci._geotiff import require_whole_geotiff
from ghsci.imagery.ee_emulation import Layer, Points
from ghsci.imagery.grid import Grid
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
        "cells": Points.on(Grid.covering(crs, buffer.bounds, scale_m)),
        "lattice": Points.on(Grid.covering("EPSG:4326", around, step)),
    }


def grid_of(points: Points) -> Grid:
    """The grid ``points`` are the centres of (legacy's grids are)."""
    if points.grid is None:
        raise ValueError("legacy's grids are a Grid's centres; these points are not")
    return points.grid


def band_names(keys: Iterable[str]) -> list[str]:
    """A grid file's bands for ``keys``: each key's values, then its mask."""
    return [band for key in keys for band in (key, f"{key}_mask")]


def write_grid(path: Path, grid: Grid, stack: npt.NDArray[np.float64]) -> None:
    """``stack`` (bands in :func:`band_names` order) on ``grid`` as float64 GeoTIFF."""
    import rasterio

    with rasterio.open(path, "w", **grid.profile(len(stack), "float64", None)) as out:
        out.write(stack)
    require_whole_geotiff(path)


def write_grids(
    layers: dict[str, dict[str, Layer]], grids: dict[str, Points], dest: Path
) -> list[str]:
    """``layers`` as one GeoTIFF per grid in ``dest`` (``cells.tif``,
    ``lattice.tif``): each layer's values, NaN where there is none, then its mask.
    Returns the bands' names, in file order."""
    for name, points in grids.items():
        stack = [band for key in layers for band in layers[key][name]]
        write_grid(dest / f"{name}.tif", grid_of(points), np.stack(stack))
    return band_names(layers)


def read_files(bands: list[str], files: dict[str, Path]) -> dict[str, dict[str, Layer]]:
    """What :func:`write_grids` wrote as ``bands``, from each grid's file (a stored
    layer reads its own with ``ghsci.loaders.builtins._imagery_layers.Layer.grids``)."""
    import rasterio

    keys = bands[::2]
    if bands != band_names(keys):
        raise ValueError(f"not a grid file's bands: {bands}")
    found: dict[str, dict[str, Layer]] = {key: {} for key in keys}
    for name, path in files.items():
        with rasterio.open(path) as src:
            if src.count != len(bands):
                raise ValueError(f"{path} has {src.count} bands, not {len(bands)}")
            read = src.read().astype(np.float64)
        for index, key in enumerate(keys):
            found[key][name] = (read[2 * index], read[2 * index + 1])
    return found


__all__ = [
    "DEGREE_KM",
    "FIRST_YEAR",
    "MIN_AREA_KM2",
    "NORTHERNMOST_DEG",
    "STUDY_BUFFER_M",
    "band_names",
    "grid_of",
    "grids",
    "read_files",
    "scale_m",
    "unmeasured",
    "write_grid",
    "write_grids",
]
