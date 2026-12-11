"""A raster grid: CRS, top-left corner, square pixel size and shape."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
import shapely
from rasterio.transform import from_origin


@dataclass(frozen=True)
class Grid:
    """A raster grid: CRS, top-left corner, square pixel size and shape."""

    crs: str
    west: float
    north: float
    res: float
    width: int
    height: int

    @classmethod
    def covering(
        cls,
        crs: str,
        bounds: tuple[float, float, float, float],
        res: float,
        corner: tuple[float, float] = (0.0, 0.0),
    ) -> Grid:
        """The grid aligned on ``corner`` plus multiples of ``res`` that covers
        ``bounds`` (west, south, east, north in ``crs``)."""
        x, y = corner
        west = np.floor((bounds[0] - x) / res) * res + x
        south = np.floor((bounds[1] - y) / res) * res + y
        east = np.ceil((bounds[2] - x) / res) * res + x
        north = np.ceil((bounds[3] - y) / res) * res + y
        return cls(
            crs=crs,
            west=float(west),
            north=float(north),
            res=res,
            width=round((east - west) / res),
            height=round((north - south) / res),
        )

    @property
    def transform(self) -> Any:
        return from_origin(self.west, self.north, self.res, self.res)

    @property
    def shape(self) -> tuple[int, int]:
        return (self.height, self.width)

    def centres(
        self,
    ) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
        """Each pixel's centre (x, y), each of ``shape``, rows from the north."""
        x = self.west + (np.arange(self.width) + 0.5) * self.res
        y = self.north - (np.arange(self.height) + 0.5) * self.res
        xx, yy = np.meshgrid(x, y)
        return xx, yy

    def squares(self) -> list[Any]:
        """Each pixel as a polygon in ``crs``, row by row from the top left, so what is
        read over them reshapes with ``shape``."""
        rows, columns = np.indices(self.shape)
        west, north = self.west + columns * self.res, self.north - rows * self.res
        return list(shapely.box(west, north - self.res, west + self.res, north).flat)

    def profile(self, count: int, dtype: str, nodata: float | None) -> dict[str, Any]:
        """A tiled, compressed GeoTIFF profile for this grid."""
        return {
            "driver": "GTiff",
            "width": self.width,
            "height": self.height,
            "count": count,
            "dtype": dtype,
            "crs": self.crs,
            "transform": self.transform,
            "nodata": nodata,
            "compress": "deflate",
            "tiled": True,
        }
