"""Local climate zones: the published global map, ranked by the heat each zone keeps."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import numpy.typing as npt
import rasterio
from rasterio.enums import Resampling
from rasterio.warp import reproject

from ghsci.imagery.read import Grid

#: Demuzere et al. (2022), Earth System Science Data 14:3835, CC BY 4.0
#: (https://doi.org/10.5281/zenodo.8419340).
URL = "https://zenodo.org/records/8419340/files/lcz_filter_v3.tif"
VERSION = "v3.0.0"
#: The map's own scale. A square takes its majority from a grid this fine in its own
#: CRS: read straight onto a rotated CRS, each square would cover its bounding box.
RES_M = 100.0
_NO_ZONE = 0

#: The zones from the one that keeps the least heat to the one that keeps the most, in
#: legacy's order (branch ``earth-engine``, ``_earth_engine_indicators.py:1816-1861``).
_HEAT_ORDER = (17, 11, 12, 13, 14, 9, 6, 16, 7, 4, 5, 10, 8, 1, 3, 2, 15)
_RANK = np.full(len(_HEAT_ORDER) + 1, np.nan)
_RANK[list(_HEAT_ORDER)] = np.arange(1, len(_HEAT_ORDER) + 1)


def heat_rank(zones: Path, lattice: Grid) -> npt.NDArray[np.float64]:
    """Each square of ``lattice`` (same CRS, coarser): the rank of the zone covering
    most of it, 1 to 17, NaN where the file ``zones`` has no zone."""
    block = np.zeros(lattice.shape, np.uint8)
    with rasterio.open(zones) as src:
        reproject(
            src.read(1),
            block,
            src_transform=src.transform,
            src_crs=src.crs,
            src_nodata=_NO_ZONE,
            dst_transform=lattice.transform,
            dst_crs=lattice.crs,
            dst_nodata=_NO_ZONE,
            resampling=Resampling.mode,
        )
    return np.asarray(_RANK[block], np.float64)
