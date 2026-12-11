"""A stack of bands on a grid as GeoTIFF bytes: what Earth Engine's ``computePixels``
answers, for fakes of ``earth_engine_client.computed``."""

from __future__ import annotations

from typing import Any

from rasterio.io import MemoryFile

from ghsci.imagery.grid import Grid


def geotiff_bytes(stack: Any, grid: Grid) -> bytes:
    """``stack`` (bands, rows, columns) on ``grid``, in its own dtype."""
    with MemoryFile() as memory:
        profile = grid.profile(len(stack), str(stack.dtype), None)
        with memory.open(**profile) as dst:
            dst.write(stack)
        return bytes(memory.read())
