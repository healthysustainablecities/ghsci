"""Reading one band of a remote cloud-optimised GeoTIFF onto a target grid."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt
import rasterio
import shapely
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from rasterio.windows import Window, intersect

from ghsci.imagery.stac import gdal_env
from ghsci.retrying import RetryPolicy, retry_transient

if TYPE_CHECKING:
    from ghsci.caching import Cache

#: Whole reads are retried: a dropped connection would otherwise drop the scene,
#: and a composite missing a scene is a different composite.
READ_RETRY = RetryPolicy(max_attempts=5, initial_delay_seconds=5.0)

#: Image blocks kept on disk, least recently used out first. They are kept as pixels:
#: a city-year of green space at 40 m takes 0.15 GB (Las Palmas), 1.2 GB (Turin) or
#: 5.8 GB (Rome), and urban heat's hot season, with Landsat, 0.14 GB (Las Palmas) or
#: 3.4 GB (Greater London). So a few cities.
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


def _open_at(href: str, level: int | None) -> Any:
    """``href`` as its smaller copy ``level``; with no level, as itself. A copy is read
    only from a file that says its copies are averages: any other is another raster."""
    if level is None:
        return rasterio.open(href)
    try:
        src = rasterio.open(href, overview_level=level)
    except rasterio.errors.RasterioIOError:
        # a lost connection fails here again, and is retried; a file with no such
        # copy opens, and is not
        with rasterio.open(href) as whole:
            if level >= len(whole.overviews(1)):
                raise ValueError(f"{href}: no smaller copy at level {level}") from None
        raise
    declared = src.tags().get("OVR_RESAMPLING_ALG", "")
    if not declared:
        # GDAL's own writer says it on the main image only
        with rasterio.open(href) as whole:
            declared = whole.tags(ns="IMAGE_STRUCTURE").get("OVERVIEW_RESAMPLING", "")
    if declared.upper() != "AVERAGE":
        src.close()
        raise ValueError(f"{href}: its smaller copies are not declared average")
    return src


def read_with_retry[T](
    href: str,
    read: Callable[[Any], T],
    *,
    level: int | None = None,
    timeout_s: int = 120,
) -> T:
    """``read(src)`` on the open file ``href``, or on its smaller copy ``level``, the
    whole read retried."""

    def attempt(cache: bool) -> T:
        env = gdal_env(timeout_s)
        if not cache:
            # after a failure, bypass GDAL's block cache for this file: a truncated
            # block would otherwise be served again
            env |= {
                "CPL_VSIL_CURL_NON_CACHED": f"/vsicurl/{href}",
                "VSI_CACHE": "FALSE",
            }
        with rasterio.Env(**env), _open_at(href, level) as src:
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


def pixels_from(
    grid: Grid, crs: str, west: float, north: float
) -> tuple[npt.NDArray[np.int32], npt.NDArray[np.int32]]:
    """For each pixel of ``grid``, the row and column of the pixel it takes from a
    raster of ``grid.res`` in ``crs`` whose top-left corner is ``(west, north)``. Not
    clipped: negative, or past the raster's end, is outside it.

    In the grid's CRS a pixel takes the one holding the centre of its north-west
    quarter: itself on the grid's own pixels, and the one that shares most of it on
    pixels half a pixel off. Rows and columns are then a column and a row, to index
    with together. In another CRS it takes the pixel holding its centre, and both
    arrays have the grid's shape: the caller keeps them, this module does not.
    """
    res = grid.res
    if crs == grid.crs:
        x = grid.west + (np.arange(grid.width)[None, :] + 0.25) * res
        y = grid.north - (np.arange(grid.height)[:, None] + 0.25) * res
    else:
        # pyproj pairs its inputs, it does not broadcast them: every centre is given
        x, y = Transformer.from_crs(grid.crs, crs, always_xy=True).transform(
            *np.meshgrid(
                grid.west + (np.arange(grid.width) + 0.5) * res,
                grid.north - (np.arange(grid.height) + 0.5) * res,
            )
        )
    rows = np.floor((north - y) / res).astype(np.int32)
    cols = np.floor((x - west) / res).astype(np.int32)
    rows.flags.writeable = cols.flags.writeable = False
    return rows, cols


#: A raster's pixels of one size: its CRS, its top-left corner (west, north), and its
#: height and width.
Lattice = tuple[str, float, float, int, int]


def common_grid(
    lattices: Iterable[Lattice], bounds: tuple[float, float, float, float], res: float
) -> Grid:
    """The grid of ``res`` over ``bounds`` (EPSG:4326) on the pixels most of
    ``lattices`` have: in the CRS most carry, on the corner most of those share. A tie
    goes to the smaller offsets, east first."""
    lattices = list(lattices)
    crs = Counter(lattice[0] for lattice in lattices).most_common(1)[0][0]
    corners = Counter(
        (west % res, north % res)
        for tile_crs, west, north, _, _ in lattices
        if tile_crs == crs
    )
    most = max(corners.values())
    corner = min(c for c, n in corners.items() if n == most)
    return Grid.covering(crs, transform_bounds("EPSG:4326", crs, *bounds), res, corner)


def tile_window(
    grid: Grid, lattice: Lattice, step: int = 1
) -> (
    tuple[npt.NDArray[np.int32], npt.NDArray[np.int32], npt.NDArray[np.bool_], Window]
    | None
):
    """Per pixel of ``grid``, its row and column in a window of the raster ``lattice``
    (pixels of ``grid.res``); which grid pixels that raster holds; and the window, its
    edges on multiples of ``step`` pixels. None: it holds none."""
    crs, west, north, height, width = lattice
    rows, cols = pixels_from(grid, crs, west, north)
    inside = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
    if not inside.any():
        return None
    r = np.broadcast_to(rows, grid.shape)[inside]
    c = np.broadcast_to(cols, grid.shape)[inside]
    r0, c0 = int(r.min()) // step * step, int(c.min()) // step * step
    r1 = -(-(int(r.max()) + 1) // step) * step
    c1 = -(-(int(c.max()) + 1) // step) * step
    return rows - r0, cols - c0, inside, Window(c0, r0, c1 - c0, r1 - r0)


@contextmanager
def block_store(ctx: Any) -> Iterator[Cache | None]:
    """The image blocks already downloaded, kept under a ``LoaderContext``'s shared
    cache for every project and run, for ``read_band`` and ``read_window``; ``None``
    with no such cache, and when the operator asked for fresh bytes. Not on
    ``ctx.force_refresh``: a repair sets that too, and rebuilding an output is no reason
    to fetch a scene again.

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


def _side_by_side(blocks: list[Window]) -> list[list[Window]]:
    """``blocks`` of one image, in the image's order, as runs of blocks side by side
    along a row."""
    runs: list[list[Window]] = []
    for block in blocks:
        last = runs[-1][-1] if runs else None
        if last and (last.row_off, last.col_off + last.width) == (
            block.row_off,
            block.col_off,
        ):
            runs[-1].append(block)
        else:
            runs.append([block])
    return runs


def _window_pixels(
    src: Any,
    href: str,
    window: Window,
    where: npt.NDArray[np.bool_] | None,
    level: int | None,
    blocks: Cache | None,
) -> npt.NDArray[Any]:
    """The pixels of ``window``, in the rows and columns of the open ``src``, from its
    blocks. A block with no pixel ``where`` is not read; one in ``blocks`` is not
    downloaded again, and whole blocks are kept, so another window finds them."""
    dtype = np.dtype(src.dtypes[0])
    out = np.full((window.height, window.width), src.nodata or 0, dtype)
    # no signature in the key: it changes, the file does not
    name = href.split("?")[0] if level is None else f"{href.split('?')[0]}|{level}"

    def shared(block: Window) -> tuple[Any, Any]:
        """The pixels ``block`` and the window share, as slices of each."""
        part = block.intersection(window)
        in_window, in_block = (
            Window(
                part.col_off - whole.col_off,
                part.row_off - whole.row_off,
                part.width,
                part.height,
            ).toslices()
            for whole in (window, block)
        )
        return in_window, in_block

    def place(block: Window, data: npt.NDArray[Any]) -> None:
        in_window, in_block = shared(block)
        out[in_window] = data[in_block]

    absent: list[Window] = []
    for _, block in src.block_windows(1):
        if not intersect(block, window):
            continue
        if where is not None and not where[shared(block)[0]].any():
            continue
        kept = (
            None
            if blocks is None
            else blocks.get(f"{name}|{block.row_off}|{block.col_off}")
        )
        # a block of another length was kept by other code, or is damaged: read it again
        if kept is None or len(kept) != block.height * block.width * dtype.itemsize:
            absent.append(block)
        else:
            place(block, np.frombuffer(kept, dtype).reshape(block.height, block.width))
    # Blocks side by side are one stretch of the file: read together they are one
    # request, not one each. A row at a time: asked for several rows, GDAL opens a
    # connection for each at once, and a large window then takes hundreds (Rome at 40 m:
    # 772 sockets, and 189 to 201 s against 108 to 126 s).
    for run in _side_by_side(absent):
        top, left = run[0].row_off, run[0].col_off
        width = run[-1].col_off + run[-1].width - left
        read = src.read(1, window=Window(left, top, width, run[0].height))
        for block in run:
            data: npt.NDArray[Any] = read[
                :, block.col_off - left : block.col_off - left + block.width
            ]
            if blocks is not None:
                blocks.set(f"{name}|{block.row_off}|{block.col_off}", data.tobytes())
            place(block, data)
    return out


def read_window(
    href: str,
    window: Window,
    where: npt.NDArray[np.bool_] | None = None,
    *,
    level: int | None = None,
    blocks: Cache | None = None,
    timeout_s: int = 120,
) -> npt.NDArray[Any]:
    """Band 1 of ``href`` as its smaller copy ``level`` (``None``: its own pixels), the
    pixels of ``window`` in that image's rows and columns.

    Read by its blocks through ``blocks``, as ``read_band`` does, each level keeping
    its own blocks. A block with no pixel ``where`` (``None`` wants all) is not read:
    those pixels, and pixels outside the file, are the file's nodata, or 0.
    """
    return read_with_retry(
        href,
        lambda src: _window_pixels(src, href, window, where, level, blocks),
        level=level,
        timeout_s=timeout_s,
    )


def read_band(
    href: str,
    grid: Grid,
    where: npt.NDArray[np.bool_],
    *,
    blocks: Cache | None = None,
    timeout_s: int = 120,
) -> npt.NDArray[Any]:
    """Band 1 of ``href`` on ``grid``, downloading what the pixels ``where`` needs.

    A file on the grid's own pixels is read by its blocks, and a block with no
    pixel ``where`` is not read: those pixels are the file's nodata, or 0. A block in
    ``blocks`` is not downloaded again, and whole blocks are kept, so another grid finds
    them. Any other file is warped whole.
    """

    def read(src: Any) -> npt.NDArray[Any]:
        corner = _corner_in(src, grid)
        if corner is None:
            return _warped(src, grid)
        col, row = corner
        window = Window(col, row, grid.width, grid.height)
        return _window_pixels(src, href, window, where, None, blocks)

    return read_with_retry(href, read, timeout_s=timeout_s)
