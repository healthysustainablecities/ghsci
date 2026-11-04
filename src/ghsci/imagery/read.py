"""Reading one band of a remote cloud-optimised GeoTIFF onto a target grid."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT

from ghsci.imagery.stac import gdal_env
from ghsci.retrying import RetryPolicy, retry_transient

#: Whole reads are retried: a dropped connection would otherwise drop the scene,
#: and a composite missing a scene is a different composite.
READ_RETRY = RetryPolicy(max_attempts=5, initial_delay_seconds=5.0)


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
        cls, crs: str, bounds: tuple[float, float, float, float], res: float
    ) -> Grid:
        """The grid aligned on multiples of ``res`` that covers ``bounds``
        (west, south, east, north in ``crs``)."""
        west, south = np.floor(bounds[0] / res) * res, np.floor(bounds[1] / res) * res
        east, north = np.ceil(bounds[2] / res) * res, np.ceil(bounds[3] / res) * res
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


def read_with_retry[T](
    href: str, read: Callable[[Any], T], *, timeout_s: int = 120
) -> T:
    """``read(src)`` on the open file ``href``, the whole read retried."""

    def attempt(cache: bool) -> T:
        env = gdal_env(timeout_s)
        if not cache:
            # after a failure, bypass GDAL's block cache for this file: a truncated
            # block would otherwise be served again
            env |= {
                "CPL_VSIL_CURL_NON_CACHED": f"/vsicurl/{href}",
                "VSI_CACHE": "FALSE",
            }
        with rasterio.Env(**env), rasterio.open(href) as src:
            return read(src)

    attempts = iter(range(READ_RETRY.max_attempts))
    return retry_transient(
        lambda: attempt(next(attempts) == 0),
        policy=READ_RETRY,
        retry_on=rasterio.errors.RasterioIOError,
    )


def read_onto(
    href: str,
    grid: Grid,
    *,
    resampling: Resampling = Resampling.nearest,
    timeout_s: int = 120,
) -> npt.NDArray[Any]:
    """Band 1 of ``href`` warped onto ``grid`` (pixels outside the file read as the
    file's nodata, or 0)."""

    def warped(src: Any) -> npt.NDArray[Any]:
        with WarpedVRT(
            src,
            crs=grid.crs,
            transform=grid.transform,
            width=grid.width,
            height=grid.height,
            resampling=resampling,
        ) as vrt:
            return np.asarray(vrt.read(1))

    return read_with_retry(href, warped, timeout_s=timeout_s)
