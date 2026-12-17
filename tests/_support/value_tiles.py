"""What a value tile shows, for tests: where a cell falls, and its decoded values."""

from __future__ import annotations

import warnings

import numpy as np
from pyproj import Transformer
from rasterio.errors import NotGeoreferencedWarning
from rasterio.io import MemoryFile

from ghsci.spatial.geo import MERCATOR_HALF
from ghsci.spatial.lattice import Lattice, cell_square
from ghsci.spatial.value_raster import RasterFacts


def cell_pixel(
    lattice: Lattice, row: int, col: int, z: int
) -> tuple[tuple[int, int], tuple[int, int]]:
    """The tile ``(x, y)`` the centre of cell ``(row, col)`` is in, and its pixel
    ``(row, column)`` there."""
    minx, miny, maxx, maxy = cell_square(lattice, row, col)
    to_mercator = Transformer.from_crs(lattice.crs, "EPSG:3857", always_xy=True)
    mx, my = to_mercator.transform((minx + maxx) / 2, (miny + maxy) / 2)
    res = 2 * MERCATOR_HALF / (256 * 2**z)
    px, py = int((mx + MERCATOR_HALF) // res), int((MERCATOR_HALF - my) // res)
    return (px // 256, py // 256), (py % 256, px % 256)


def decode_tile(png: bytes, facts: RasterFacts) -> np.ndarray:
    """The value of each pixel; NaN for no data."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NotGeoreferencedWarning)
        with MemoryFile(png) as memfile, memfile.open() as src:
            rgb = src.read().astype(np.int64)
    codes = (rgb[0] << 16) | (rgb[1] << 8) | rgb[2]
    return np.where(codes == 0, np.nan, facts.vmin + (codes - 1) * facts.step)
