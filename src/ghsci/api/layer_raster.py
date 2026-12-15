"""One band of a raster layer's file, as the map draws it.

A layer's file is small (a city at 30 to 50 m: a few hundred pixels across, about
1,700 for a London-size area), so the whole band goes to the browser in one answer
and the browser colours it: classes, palette and legend are the frontend's, as for
every other map. The band is warped to the map's projection with nearest neighbour,
so a pixel stays a pixel and its four corners are exact.
"""

from __future__ import annotations

import base64
import math
from pathlib import Path

import numpy as np
import rasterio
from pydantic import BaseModel, ConfigDict
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds

from ghsci.spatial.layer_registry import ValueUnit

#: Above this the band is read coarser. A city's layer is far below it.
MAX_PIXELS = 4_000_000
NODATA = -32768
_MAP_CRS = "EPSG:3857"


class LayerRaster(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int
    height: int
    bounds: tuple[float, float, float, float]
    """West, south, east, north, in degrees: the picture's edges on the map."""
    scale: int
    """A value is its integer divided by this."""
    nodata: int = NODATA
    unit: ValueUnit
    values: str
    """``width * height`` little-endian 16-bit integers, rows from the north, in
    base64."""


def layer_raster(path: Path, band: int, *, scale: int, unit: ValueUnit) -> LayerRaster:
    with (
        rasterio.open(path) as src,
        WarpedVRT(
            src,
            crs=_MAP_CRS,
            resampling=Resampling.nearest,
            src_nodata=np.nan,
            nodata=np.nan,
        ) as vrt,
    ):
        shrink = max(1.0, math.sqrt(vrt.width * vrt.height / MAX_PIXELS))
        shape = (math.ceil(vrt.height / shrink), math.ceil(vrt.width / shrink))
        values = vrt.read(band, out_shape=shape, resampling=Resampling.nearest)
        bounds = transform_bounds(_MAP_CRS, "EPSG:4326", *vrt.bounds)
    scaled = np.clip(np.round(values * scale), NODATA + 1, -NODATA - 1)
    packed = np.where(np.isfinite(values), scaled, NODATA).astype("<i2")
    return LayerRaster(
        width=shape[1],
        height=shape[0],
        bounds=bounds,
        scale=scale,
        unit=unit,
        values=base64.b64encode(packed.tobytes()).decode("ascii"),
    )


__all__ = ["MAX_PIXELS", "NODATA", "LayerRaster", "layer_raster"]
