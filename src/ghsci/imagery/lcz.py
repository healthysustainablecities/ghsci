"""Local climate zones: the published global map, ranked by the heat each zone keeps."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import rasterio
from rasterio.features import geometry_window
from rasterio.transform import array_bounds
from rasterio.warp import transform_bounds
from shapely.geometry import box

from ghsci.imagery.grid import Grid
from ghsci.imagery.read import read_with_retry
from ghsci.imagery.zonal import squares_to_cells, zonal

#: Demuzere et al. (2022), Earth System Science Data 14:3835, CC BY 4.0
#: (https://doi.org/10.5281/zenodo.8419340).
URL = "https://zenodo.org/records/8419340/files/lcz_filter_v3.tif"
VERSION = "v3.0.0"
_NO_ZONE = 0
#: The zones from the one that keeps the least heat to the one that keeps the most, in
#: legacy's order (branch ``earth-engine``, ``_earth_engine_indicators.py:1816-1861``).
_HEAT_ORDER = (17, 11, 12, 13, 14, 9, 6, 16, 7, 4, 5, 10, 8, 1, 3, 2, 15)
#: A zone's rank, 1 to 17, by its number; NaN for no zone. Both heat methods' table.
RANK = np.full(len(_HEAT_ORDER) + 1, np.nan)
RANK[list(_HEAT_ORDER)] = np.arange(1, len(_HEAT_ORDER) + 1)


def clip(lattice: Grid, out: Path) -> None:
    """The map's own pixels under ``lattice``, in its own CRS, as the file ``out``."""

    def save(src: Any) -> None:
        bounds = array_bounds(lattice.height, lattice.width, lattice.transform)
        window = geometry_window(
            src, [box(*transform_bounds(lattice.crs, src.crs, *bounds))]
        )
        with rasterio.open(
            out,
            "w",
            driver="GTiff",
            width=window.width,
            height=window.height,
            count=1,
            dtype="uint8",
            crs=src.crs,
            transform=src.window_transform(window),
            nodata=_NO_ZONE,
            compress="deflate",
        ) as zones:
            zones.write(src.read(1, window=window), 1)

    read_with_retry(URL, save)


def heat_rank(zones: Path, lattice: Grid) -> npt.NDArray[np.float64]:
    """Each square of ``lattice``: the rank of the zone covering most of it, the higher
    zone in a tie, 1 to 17, NaN where the file ``zones`` has no zone."""
    found = zonal(zones, lattice.squares(), ["mode"], geometry_crs=lattice.crs)
    zone = np.nan_to_num(found["mode"].to_numpy(float), nan=_NO_ZONE).astype(np.uint8)
    return np.asarray(RANK[zone].reshape(lattice.shape), np.float64)


def cell_rank(
    ranks: npt.NDArray[np.float64], lattice: Grid, geometries: list[Any]
) -> npt.NDArray[np.float64]:
    """Each of ``geometries`` (EPSG:4326): the rank covering most of it, because a rank
    has no mean, NaN with none. ``ranks`` is on ``lattice``, NaN on a square with none."""
    return squares_to_cells(ranks[np.newaxis], lattice, geometries, op="mode")[:, 0]
