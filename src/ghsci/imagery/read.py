"""Reading one band of a remote cloud-optimised GeoTIFF onto a target grid."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window, intersect

from ghsci.imagery.stac import gdal_env
from ghsci.retrying import RetryPolicy, retry_transient

if TYPE_CHECKING:
    from ghsci.caching import Cache

#: Whole reads are retried: a dropped connection would otherwise drop the scene,
#: and a composite missing a scene is a different composite.
READ_RETRY = RetryPolicy(max_attempts=5, initial_delay_seconds=5.0)

#: Image blocks kept on disk, least recently used out first: about 1.2 GB a city-year
#: at 10 m on one tile, so a few cities.
_BLOCK_STORE_BYTES = 16 * 1024**3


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


def _warped(
    src: Any, grid: Grid, resampling: Resampling = Resampling.nearest
) -> npt.NDArray[Any]:
    with WarpedVRT(
        src,
        crs=grid.crs,
        transform=grid.transform,
        width=grid.width,
        height=grid.height,
        resampling=resampling,
    ) as vrt:
        return np.asarray(vrt.read(1))


def read_onto(
    href: str,
    grid: Grid,
    *,
    resampling: Resampling = Resampling.nearest,
    timeout_s: int = 120,
) -> npt.NDArray[Any]:
    """Band 1 of ``href`` warped onto ``grid`` (pixels outside the file read as the
    file's nodata, or 0)."""
    return read_with_retry(
        href, lambda src: _warped(src, grid, resampling), timeout_s=timeout_s
    )


def _corner_in(src: Any, grid: Grid) -> tuple[int, int] | None:
    """The column and row of ``grid``'s top-left pixel in ``src``, when every pixel of
    one is a pixel of the other."""
    t = src.transform
    col, row = (grid.west - t.c) / grid.res, (t.f - grid.north) / grid.res
    if (
        src.crs != grid.crs
        or (t.a, t.b, t.d, t.e) != (grid.res, 0, 0, -grid.res)
        or col % 1
        or row % 1
    ):
        return None
    return int(col), int(row)


@contextmanager
def block_store(ctx: Any) -> Iterator[Cache | None]:
    """The image blocks already downloaded, kept under a ``LoaderContext``'s shared
    cache for every project and run, for ``read_band``; ``None`` with no such cache,
    and when the operator asked for fresh bytes. Not on ``ctx.force_refresh``: a repair
    sets that too, and rebuilding an output is no reason to fetch a scene again.

    Scenes are immutable, so a block never expires. Clear downloads deletes the file,
    and the store copes; like any cache, a failing one only costs the download.
    """
    if (
        ctx.cache_dir is None
        or not ctx.cache_enabled
        or ctx.source_update_mode == "force_redownload"
    ):
        yield None
        return
    from ghsci.caching import fail_open
    from ghsci.storage.sqlite.tile_cache import SqliteTileStore

    store = SqliteTileStore(
        ctx.cache_dir / "imagery" / "blocks.sqlite",
        max_entries=0,
        max_bytes=_BLOCK_STORE_BYTES,
        ttl_s=0,
    )
    try:
        yield fail_open(store, "imagery_blocks")
    finally:
        store.close()


def read_band(
    href: str,
    grid: Grid,
    where: npt.NDArray[np.bool_],
    *,
    blocks: Cache | None = None,
    timeout_s: int = 120,
) -> npt.NDArray[Any]:
    """Band 1 of ``href`` on ``grid``, downloading what the pixels ``where`` needs.

    A file on the grid's own pixels is read a block at a time, and a block with no
    pixel ``where`` is not read: those pixels are the file's nodata, or 0. A block in
    ``blocks`` is not downloaded again, and whole blocks are kept, so another grid finds
    them. Any other file is warped whole.
    """

    def block_pixels(src: Any, block: Window) -> npt.NDArray[Any]:
        # no signature in the key: it changes, the file does not
        key = f"{href.split('?')[0]}|{block.row_off}|{block.col_off}"
        kept = None if blocks is None else blocks.get(key)
        if kept is not None:
            shape = (block.height, block.width)
            return np.frombuffer(kept, src.dtypes[0]).reshape(shape)
        data: npt.NDArray[Any] = src.read(1, window=block)
        if blocks is not None:
            blocks.set(key, data.tobytes())
        return data

    def read(src: Any) -> npt.NDArray[Any]:
        corner = _corner_in(src, grid)
        if corner is None:
            return _warped(src, grid)
        col, row = corner
        out = np.full(grid.shape, src.nodata or 0, src.dtypes[0])
        wanted = Window(col, row, grid.width, grid.height)
        for _, block in src.block_windows(1):
            if not intersect(block, wanted):
                continue
            part = block.intersection(wanted)
            on_grid = Window(
                part.col_off - col, part.row_off - row, part.width, part.height
            ).toslices()
            if where[on_grid].any():
                in_block = Window(
                    part.col_off - block.col_off,
                    part.row_off - block.row_off,
                    part.width,
                    part.height,
                ).toslices()
                out[on_grid] = block_pixels(src, block)[in_block]
        return out

    return read_with_retry(href, read, timeout_s=timeout_s)
