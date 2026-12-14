"""How Earth Engine evaluates an image at an output pixel (ADR 0019; heat's ``legacy_open`` route).

Legacy computes its imagery inside Earth Engine, which evaluates every expression at the
output pixel's centre. Each input band is read there from one level of the asset's
pyramid, the level the request's pixel size picks, and the pixel that holds the centre is
taken, nearest neighbour. So reproducing legacy means reproducing which level is read and
how a level is built. The rules here were measured on Earth Engine in the parity study
(``lf_guhvi_x.py``, its primary arm); urban heat's open route uses them
(``ghsci.imagery.legacy_heat``).

- **Level.** A band is read at ``2 ** floor(log2(S) + 0.098)`` native pixels a side, where
  ``S`` is the root mean square of the output pixel's two sides in native pixels. A
  pyramid stops once the image fits one 256-pixel tile, so the level is capped there.
- **Blocks.** A level's pixel is a block of native pixels counted from the image's own
  corner: their mean over the valid ones, or the top-left one for the quality bands.
- **Mode pyramids.** A class map's level is built two by two: a parent is the class
  whose children stand for the most valid native pixels, the first child on a tie.
- **Collections.** ``ImageCollection.mean()`` is the mask-weighted mean of the images at
  the output pixel, and its mask the largest of theirs.
- **Cloud flag.** Sentinel-2's ``QA60`` bits 10 and 11 are the two bands of
  ``MSK_CLASSI_B00`` in the same product's public Google Cloud copy, at 60 m. ``QA60`` is
  empty for scenes sensed from 2022-01-25 to 2024-02-27, so legacy masks nothing there.
  Earlier scenes have no ``MSK_CLASSI`` (their ``QA60`` came from GML masks), and nor do
  the few later ones Earth Engine does not hold.
- **Region.** ``simplify(100)`` of the planar region is a Douglas-Peucker of 50 m in the
  project's CRS.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import httpx
import numpy as np
import numpy.typing as npt
import shapely
from rasterio.io import MemoryFile
from rasterio.windows import Window

from ghsci.imagery.grid import Grid
from ghsci.imagery.read import READ_RETRY
from ghsci.retrying import retry_transient
from ghsci.spatial.geo import reproject_coordinates

if TYPE_CHECKING:
    from ghsci.caching import Cache

#: The measured offset of the level rule (parity study, amendment 6).
LEVEL_C = 0.098
#: A pyramid's top level is the first at which the image fits one tile of this side.
_TOP_TILE_PX = 256

#: ``QA60`` is empty for scenes sensed in [first, last).
QA60_EMPTY = ("2022-01-25", "2024-02-28")
QA60_M = 60
_OPAQUE, _CIRRUS = 1 << 10, 1 << 11
#: Either bit: the pixel is cloud.
QA60_CLOUD = _OPAQUE | _CIRRUS

_SIMPLIFY_M = 50.0

_BUCKET = "gcp-public-data-sentinel-2"
_LIST_URL = f"https://storage.googleapis.com/storage/v1/b/{_BUCKET}/o"
_FILE_URL = f"https://storage.googleapis.com/{_BUCKET}/"
#: Kept in the block store for a product the bucket has no mask for.

#: JP2OpenJPEG read from several threads returned all-zero masks, with no error.
_JP2_LOCK = threading.Lock()

#: A band at the output pixels: its values, NaN with none, and its mask, 0 to 1.
Layer = tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]


@dataclass(frozen=True, eq=False)
class Points:
    """The centres of an output grid's pixels (``x`` and ``y``, of one shape), their
    CRS, the pixel's side in that CRS's units, and the grid itself when they are one
    (``on``); ``None`` for points that are not a grid's centres."""

    x: npt.NDArray[np.float64]
    y: npt.NDArray[np.float64]
    crs: str
    res: float
    grid: Grid | None = None

    @classmethod
    def on(cls, grid: Grid) -> Points:
        """The centres of ``grid``'s pixels."""
        return cls(*grid.centres(), grid.crs, grid.res, grid)

    def in_crs(
        self, crs: str
    ) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
        """The centres in ``crs``."""
        if crs == self.crs:
            return self.x, self.y
        # the shared, cached transformer: building one costs more than a scene's read
        x, y = reproject_coordinates(self.x, self.y, src_crs=self.crs, dst_crs=crs)
        return np.asarray(x, np.float64), np.asarray(y, np.float64)

    def squares(self) -> npt.NDArray[np.object_]:
        """Each pixel as a polygon in the grid's CRS, of the points' shape."""
        half = self.res / 2
        return np.asarray(
            shapely.box(self.x - half, self.y - half, self.x + half, self.y + half),
            dtype=object,
        )


def pyramid_factor(native: float, size: int, source_crs: str, points: Points) -> int:
    """How many native pixels a side the level a request for ``points`` reads has, for
    a band of ``native`` pixels (in ``source_crs`` units) on an image ``size`` pixels
    along its longer side. The output pixel is measured at the grid's mean centre."""
    x, y = float(np.mean(points.x)), float(np.mean(points.y))
    half = points.res / 2
    sides = []
    for dx, dy in ((half, 0.0), (0.0, half)):
        (xa, xb), (ya, yb) = reproject_coordinates(
            np.array([x - dx, x + dx]),
            np.array([y - dy, y + dy]),
            src_crs=points.crs,
            dst_crs=source_crs,
        )
        sides.append(float(np.hypot(xb - xa, yb - ya)) / native)
    side = float(np.sqrt((sides[0] ** 2 + sides[1] ** 2) / 2))
    top = 1
    while np.ceil(size / top) > _TOP_TILE_PX:
        top *= 2
    return max(1, min(int(2 ** np.floor(np.log2(side) + LEVEL_C)), top))


def block_reduce(
    read: Callable[[Window], npt.NDArray[Any]],
    origin: tuple[float, float],
    pixel: float,
    source_crs: str,
    factor: int,
    points: Points,
    *,
    how: Literal["mean", "sample"],
    valid: Callable[[npt.NDArray[Any]], npt.NDArray[np.bool_]],
) -> Layer:
    """The pyramid level of ``factor`` native pixels a side, at each of ``points``.

    Blocks are counted from ``origin``, the image's west and north edges, in pixels of
    ``pixel``. ``read`` gives the native pixels of one window, which may run past the
    image, and ``valid`` says which of them count. ``mean`` is the mean of a block's
    valid pixels, masked by their share of the block (Earth Engine's mean pyramid: a
    level's mask is the mean of its pixels' masks); ``sample`` is its top-left pixel, masked by that pixel alone.
    """
    x, y = points.in_crs(source_crs)
    west, north = origin
    rows = np.floor((north - y) / (pixel * factor)).astype(np.int64)
    cols = np.floor((x - west) / (pixel * factor)).astype(np.int64)
    r0, c0 = int(rows.min()), int(cols.min())
    height, width = int(rows.max()) - r0 + 1, int(cols.max()) - c0 + 1
    native = read(Window(c0 * factor, r0 * factor, width * factor, height * factor))

    def blocks(pixels: npt.NDArray[Any]) -> npt.NDArray[Any]:
        """One row per block: its pixels, the top-left first."""
        split = pixels.reshape(height, factor, width, factor)
        return split.transpose(0, 2, 1, 3).reshape(height, width, factor * factor)

    values, counted = blocks(native).astype(np.float64), blocks(valid(native))
    if how == "sample":
        level = np.where(counted[..., 0], values[..., 0], np.nan)
        share = counted[..., 0].astype(np.float64)
    else:
        count = counted.sum(axis=-1)
        total = np.where(counted, values, 0.0).sum(axis=-1)
        level = np.where(count > 0, total / np.maximum(count, 1), np.nan)
        share = count / factor**2
    at = (rows - r0, cols - c0)
    return level[at], share[at]


def mode_pyramid(
    read: Callable[[Window], npt.NDArray[Any]],
    origin: tuple[float, float],
    pixel: float,
    factor: int,
    points: Points,
    source_crs: str,
) -> Layer:
    """A class map's pyramid level of ``factor`` native pixels a side, at each of
    ``points``: the class, NaN with none, and a mask of 1 where there is one.

    Blocks are counted from ``origin`` as in ``block_reduce``, and class 0 is no value.
    The level is built two by two, ``log2(factor)`` times. A parent takes the class
    whose children stand for the most valid native pixels, the first child in reading
    order on a tie, and stands for all its children's valid pixels.
    """
    x, y = points.in_crs(source_crs)
    west, north = origin
    rows = np.floor((north - y) / pixel).astype(np.int64) // factor
    cols = np.floor((x - west) / pixel).astype(np.int64) // factor
    r0, c0 = int(rows.min()), int(cols.min())
    height, width = int(rows.max()) - r0 + 1, int(cols.max()) - c0 + 1
    classes = read(
        Window(c0 * factor, r0 * factor, width * factor, height * factor)
    ).astype(np.int16)
    weight = (classes > 0).astype(np.int64)

    def children(pixels: npt.NDArray[Any]) -> npt.NDArray[Any]:
        """One row per parent: its four children, in reading order."""
        h, w = pixels.shape[0] // 2, pixels.shape[1] // 2
        return pixels.reshape(h, 2, w, 2).transpose(0, 2, 1, 3).reshape(h, w, 4)

    for _ in range(int(math.log2(factor))):
        of, stands_for = children(classes), children(weight)
        votes = np.stack(
            [
                ((of == of[..., i : i + 1]) * stands_for).sum(-1) * (of[..., i] > 0)
                for i in range(4)
            ],
            -1,
        )
        winner = np.take_along_axis(of, votes.argmax(-1)[..., None], -1)[..., 0]
        classes = np.where(votes.max(-1) > 0, winner, 0)
        weight = stands_for.sum(-1)
    found = classes[rows - r0, cols - c0].astype(np.float64)
    return np.where(found > 0, found, np.nan), (found > 0).astype(np.float64)


def in_memory(pixels: npt.NDArray[Any]) -> Callable[[Window], npt.NDArray[Any]]:
    """``pixels`` by window, for ``block_reduce``: zeros past their edges."""

    def read(window: Window) -> npt.NDArray[Any]:
        out = np.zeros((int(window.height), int(window.width)), pixels.dtype)
        r0, c0 = int(window.row_off), int(window.col_off)
        rows = slice(max(r0, 0), min(r0 + out.shape[0], pixels.shape[0]))
        cols = slice(max(c0, 0), min(c0 + out.shape[1], pixels.shape[1]))
        if rows.stop > rows.start and cols.stop > cols.start:
            out[rows.start - r0 : rows.stop - r0, cols.start - c0 : cols.stop - c0] = (
                pixels[rows, cols]
            )
        return out

    return read


#: GeoTIFF tags a cut of a product carries: the product's longer side in pixels and
#: its west and north edges, which Earth Engine's pyramid is built from.
_PRODUCT_SIZE, _PRODUCT_ORIGIN = "GHSCI_PRODUCT_SIZE", "GHSCI_PRODUCT_ORIGIN"


def product_tags(size: int, origin: tuple[float, float]) -> dict[str, str]:
    """The tags that say a file is a cut of a product ``size`` pixels along its longer
    side whose west and north edges are ``origin`` (``file_at`` reads them)."""
    return {_PRODUCT_SIZE: str(size), _PRODUCT_ORIGIN: f"{origin[0]!r} {origin[1]!r}"}


def product_of(tags: dict[str, str]) -> tuple[int, tuple[float, float]] | None:
    """The product size and corner ``product_tags`` wrote, ``None`` without them."""
    if _PRODUCT_SIZE not in tags:
        return None
    west, north = map(float, tags[_PRODUCT_ORIGIN].split())
    return int(tags[_PRODUCT_SIZE]), (west, north)


def raster_at(
    read: Callable[[Window], npt.NDArray[Any]],
    transform: Any,
    crs: str,
    size: int,
    grids: dict[str, Points],
    *,
    how: Literal["mean", "sample"] = "mean",
    valid: Callable[[npt.NDArray[Any]], npt.NDArray[np.bool_]],
    origin: tuple[float, float] | None = None,
) -> dict[str, Layer]:
    """A raster at each grid's points as Earth Engine reads it: the level a request
    for the grid picks, then the block holding each point (``block_reduce``).
    ``transform`` is the raster's (north-up), ``crs`` its CRS, and ``size`` the longer
    side, in pixels, of the whole product Earth Engine would hold, which caps the
    pyramid: a cut of a national or global product passes the product's size, not the
    cut's. ``origin``, the product's west and north edges, places its blocks; it
    defaults to the raster's own (``transform`` must then be on the product's grid)."""
    pixel = abs(float(transform.a))
    west, north = origin or (float(transform.c), float(transform.f))
    # the product's corner in the raster's pixels: a window of the product's is read
    # that far over in the raster
    col, row = (
        round((west - float(transform.c)) / pixel),
        round((float(transform.f) - north) / pixel),
    )

    def shifted(w: Window) -> npt.NDArray[Any]:
        return read(Window(w.col_off + col, w.row_off + row, w.width, w.height))

    return {
        name: block_reduce(
            shifted,
            (west, north),
            pixel,
            crs,
            pyramid_factor(pixel, size, crs, points),
            points,
            how=how,
            valid=valid,
        )
        for name, points in grids.items()
    }


def file_at(
    path: Any,
    grids: dict[str, Points],
    *,
    band: int = 1,
    size: int | None = None,
    how: Literal["mean", "sample"] = "mean",
) -> dict[str, Layer]:
    """``raster_at`` on band ``band`` of the file ``path``. A pixel counts where the
    file has a value (its mask and nodata); past the file's edges nothing counts.
    ``size`` and the product's corner default to the file's ``product_tags``, else
    the file's own longer side and corner."""
    import rasterio

    with rasterio.open(path) as src:
        product = product_of(src.tags())

        def read(window: Window) -> npt.NDArray[np.float64]:
            pixels = src.read(band, window=window, boundless=True, masked=True)
            return np.asarray(pixels.astype(np.float64).filled(np.nan))

        return raster_at(
            read,
            src.transform,
            src.crs.to_string(),
            size or (product[0] if product else max(src.width, src.height)),
            grids,
            how=how,
            valid=np.isfinite,
            origin=product[1] if product else None,
        )


def collection_mean(layers: Sequence[Layer]) -> Layer:
    """``ImageCollection.mean()``: at each point the mean of the images that have a
    value, each counted once whatever its mask, and the largest of their masks."""
    if not layers:
        raise ValueError("no image in the collection")
    values = np.stack([layer[0] for layer in layers])
    masks = np.where(np.isfinite(values), np.stack([layer[1] for layer in layers]), 0.0)
    counted = masks > 0
    total = counted.sum(axis=0)
    summed = np.where(counted, values, 0.0).sum(axis=0)
    mean = np.where(total > 0, summed / np.maximum(total, 1), np.nan)
    return mean, masks.max(axis=0)


def simplified(region: Any) -> Any:
    """``region`` (in a metric CRS) as legacy's ``simplify(100)`` leaves it."""
    return region.simplify(_SIMPLIFY_M)


def _get(url: str, **kwargs: Any) -> httpx.Response:
    def attempt() -> httpx.Response:
        response = httpx.get(url, timeout=60, **kwargs)
        response.raise_for_status()
        return response

    return retry_transient(attempt, policy=READ_RETRY, retry_on=httpx.HTTPError)


def _classi_href(product_uri: str) -> str | None:
    """``MSK_CLASSI_B00`` of a product in the public bucket: the same product, else
    the same datatake and tile under another generation."""
    product = product_uri.removesuffix(".SAFE")
    parts = product.split("_")
    tile = parts[5][1:]
    base = f"L2/tiles/{tile[:2]}/{tile[2]}/{tile[3:]}/"
    for prefix in (f"{base}{product}.SAFE/GRANULE/", base + "_".join(parts[:6])):
        found = _get(_LIST_URL, params={"prefix": prefix, "maxResults": 1000}).json()
        names = (str(o["name"]) for o in found.get("items", []))
        masks = sorted(n for n in names if n.endswith("MSK_CLASSI_B00.jp2"))
        if masks:
            return _FILE_URL + masks[-1]
    return None


def _flags(blob: bytes) -> npt.NDArray[np.int32]:
    """``QA60``'s two bits from a ``MSK_CLASSI_B00`` file."""
    with _JP2_LOCK, MemoryFile(blob) as memory, memory.open() as src:
        opaque, cirrus = (src.read(band).astype(np.int32) for band in (1, 2))
    return np.asarray((opaque > 0) * _OPAQUE + (cirrus > 0) * _CIRRUS, np.int32)


def _classi(product_uri: str, blocks: Cache | None) -> npt.NDArray[np.int32] | None:
    """The flags of a product's ``MSK_CLASSI_B00`` file, about 10 KB, kept in
    ``blocks`` once it has been read. ``None`` when the bucket has none, which is not
    kept: the bucket can receive a scene after the catalogue lists it, and a store that
    remembered would leave the scene out on this machine for good."""
    key = f"qa60|{product_uri}"
    kept = None if blocks is None else blocks.get(key)
    if kept is not None:
        return _flags(kept)
    href = _classi_href(product_uri)
    if href is None:
        return None
    blob = _get(href).content
    flags = _flags(blob)  # before it is kept: a damaged file is asked for again
    if blocks is not None:
        blocks.set(key, blob)
    return flags


def qa60(
    item: dict[str, Any], *, blocks: Cache | None = None
) -> npt.NDArray[np.int32] | None:
    """A scene's ``QA60`` band as Earth Engine holds it, on the tile's 60 m pixels:
    bit 10 for opaque cloud, bit 11 for cirrus. All zeros for a scene sensed while
    ``QA60`` was empty; ``None`` for one with no ``MSK_CLASSI``. The mask's file is kept
    in ``blocks`` (``ghsci.imagery.read.block_store``), so it is listed and downloaded
    once; a scene with none is asked for again on the next build."""
    if QA60_EMPTY[0] <= str(item["properties"]["datetime"])[:10] < QA60_EMPTY[1]:
        scl = item["assets"]["scl"]
        size = float(scl["proj:transform"][0])
        rows, cols = (math.ceil(n * size / QA60_M) for n in scl["proj:shape"])
        return np.zeros((rows, cols), np.int32)
    return _classi(str(item["properties"]["s2:product_uri"]), blocks)


__all__ = [
    "LEVEL_C",
    "QA60_CLOUD",
    "QA60_EMPTY",
    "QA60_M",
    "Layer",
    "Points",
    "block_reduce",
    "collection_mean",
    "file_at",
    "in_memory",
    "pyramid_factor",
    "qa60",
    "raster_at",
    "simplified",
]
