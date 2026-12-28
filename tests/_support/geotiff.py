"""A stack of bands on a grid as GeoTIFF bytes: what Earth Engine's ``computePixels``
answers, for fakes of ``earth_engine_client.computed``."""

from __future__ import annotations

from typing import Any

import numpy as np
from rasterio.io import MemoryFile

from ghsci.imagery.grid import Grid


def tiny_geotiff() -> bytes:
    """The smallest real GeoTIFF, for a source that is staged and never read."""
    profile = {"driver": "GTiff", "width": 1, "height": 1, "count": 1, "dtype": "uint8"}
    with MemoryFile() as memory:
        with memory.open(**profile) as dst:
            dst.write(np.ones((1, 1, 1), dtype="uint8"))
        return bytes(memory.read())


def geotiff_bytes(stack: Any, grid: Grid) -> bytes:
    """``stack`` (bands, rows, columns) on ``grid``, in its own dtype."""
    with MemoryFile() as memory:
        profile = grid.profile(len(stack), str(stack.dtype), None)
        with memory.open(**profile) as dst:
            dst.write(stack)
        return bytes(memory.read())
