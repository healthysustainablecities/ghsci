"""A lattice raster served as 24-bit value tiles (ADR 0027).

The file holds the facts (``raster_facts``); a tile is the integer code of each pixel's
value in an RGB PNG (``encode_codes``). Below ``exact_zoom`` a pixel holds the block
rule's value over the cells whose centres fall in it; from ``exact_zoom`` up, and for
composites at every zoom, it holds the value of the one cell under it.
"""

from __future__ import annotations

import math
import threading
import warnings
from pathlib import Path
from typing import Literal, cast

import numpy as np
import rasterio
from pydantic import BaseModel
from pyproj import CRS, Transformer
from rasterio.crs import CRS as RioCRS
from rasterio.errors import NotGeoreferencedWarning
from rasterio.io import MemoryFile
from rasterio.transform import Affine
from rasterio.windows import Window, from_bounds

from ghsci.distributions import percentile_sample

Rule = Literal["peak", "mean", "weighted", "nearest"]

TILE = 256
TOP_CODE = 2**24 - 1
_WORLD = 40075016.686
_HALF = 20037508.342789244
_MERCATOR = "EPSG:3857"
# cells sampled along each axis to find the narrowest one in Web Mercator
_ZOOM_SAMPLES = 65
_transformers = threading.local()


def _transformer(src: str | RioCRS, dst: str | RioCRS) -> Transformer:
    """One ``Transformer`` per CRS pair and thread: building one costs ~6 ms with the
    GIL held, and one is not safe to share between threads. A file's CRS is keyed by
    its WKT: ``str`` of it searches the EPSG database, ~1 ms."""
    key = tuple(c if isinstance(c, str) else c.to_wkt() for c in (src, dst))
    cache: dict[tuple[str, ...], Transformer] = _transformers.__dict__.setdefault(
        "cache", {}
    )
    if key not in cache:
        cache[key] = Transformer.from_crs(src, dst, always_xy=True)
    return cache[key]


class RasterFacts(BaseModel):
    """What a client needs to decode and place a value raster's tiles."""

    vmin: float
    step: float
    rule: Rule
    crs: str
    transform: list[float]
    width: int
    height: int
    bounds: tuple[float, float, float, float]
    exact_zoom: int
    minzoom: int
    maxzoom: int
    percentiles: list[float]


def raster_facts(path: Path, band: int = 1) -> RasterFacts | None:
    """The facts of ``band`` of ``path`` (the value band, 3, for ``weighted``);
    ``None`` when it holds no finite value. A file with no ``GHSCI_RULE`` tag is a
    composite: ``nearest``."""
    with rasterio.open(path) as src:
        rule = cast(Rule, src.tags().get("GHSCI_RULE", "nearest"))
        values = src.read(3 if rule == "weighted" else band).astype(np.float64)
        finite = values[np.isfinite(values)]
        if finite.size == 0:
            return None
        vmin, vmax = float(finite.min()), float(finite.max())
        exact = _exact_zoom(src.crs, src.transform, src.width, src.height)
        with warnings.catch_warnings():
            # proj4js reads PROJ strings only; what the string drops is not needed
            warnings.simplefilter("ignore", UserWarning)
            proj4 = CRS.from_user_input(src.crs.to_wkt()).to_proj4()
        return RasterFacts(
            vmin=vmin,
            step=(vmax - vmin) / (TOP_CODE - 1) if vmax > vmin else 1.0,
            rule=rule,
            crs=proj4,
            transform=list(src.transform)[:6],
            width=src.width,
            height=src.height,
            bounds=_transformer(src.crs, "EPSG:4326").transform_bounds(*src.bounds),
            exact_zoom=exact,
            minzoom=0,
            maxzoom=exact + 2,
            percentiles=percentile_sample(finite.tolist()),
        )


def _exact_zoom(crs: RioCRS, transform: Affine, width: int, height: int) -> int:
    """The first zoom whose Web Mercator pixel is narrower than every cell edge of the
    lattice's extent, measured in Web Mercator on a sample of cells that includes
    the extent's border rows and columns."""
    rows = np.unique(np.linspace(0, height - 1, _ZOOM_SAMPLES).round()).astype(float)
    cols = np.unique(np.linspace(0, width - 1, _ZOOM_SAMPLES).round()).astype(float)
    # corners of the sampled cells: each sample and the corner one cell on
    rr, cc = np.meshgrid(np.union1d(rows, rows + 1), np.union1d(cols, cols + 1))
    xs = transform.c + cc * transform.a
    ys = transform.f + rr * transform.e
    mx, my = _transformer(crs, _MERCATOR).transform(xs, ys)
    # corner grids are (col, row); neighbours along each axis are cell edges
    along_rows = np.hypot(np.diff(mx, axis=1), np.diff(my, axis=1))
    along_cols = np.hypot(np.diff(mx, axis=0), np.diff(my, axis=0))
    narrowest = float(min(along_rows.min(), along_cols.min()))
    zoom = 0
    while _WORLD / (TILE * 2**zoom) >= narrowest:
        zoom += 1
    return zoom


def encode_codes(values: np.ndarray, facts: RasterFacts) -> np.ndarray:
    """The RGB bytes, shape ``(3, h, w)``, of each value's code: ``round((value -
    vmin) / step) + 1``, and 0 for no data."""
    values = values.astype(np.float64)  # float32 arithmetic would lose codes
    finite = np.isfinite(values)
    scaled = np.where(finite, (values - facts.vmin) / facts.step, 0.0)
    codes = np.where(finite, np.clip(np.round(scaled) + 1, 1, TOP_CODE), 0)
    codes = codes.astype(np.uint32)
    return np.stack([codes >> 16, (codes >> 8) & 255, codes & 255]).astype(np.uint8)


def render_tile(
    path: Path, band: int, facts: RasterFacts, z: int, x: int, y: int
) -> bytes | None:
    """The PNG of tile ``z/x/y``; ``None`` when no pixel holds a value. ``weighted``
    reads its three bands whatever ``band`` is."""
    size = 2 * _HALF / 2**z
    minx, maxy = -_HALF + x * size, _HALF - y * size
    tile_bounds = (minx, maxy - size, minx + size, maxy)
    with rasterio.open(path) as src:
        footprint = _transformer(_MERCATOR, src.crs).transform_bounds(*tile_bounds)
        # whole cells, and one more on every side: a densified footprint can miss
        # a bulge
        span = from_bounds(*footprint, transform=src.transform)
        col0 = max(math.floor(span.col_off) - 1, 0)
        row0 = max(math.floor(span.row_off) - 1, 0)
        col1 = min(math.ceil(span.col_off + span.width) + 1, src.width)
        row1 = min(math.ceil(span.row_off + span.height) + 1, src.height)
        if col1 <= col0 or row1 <= row0:
            return None
        window = Window(col0, row0, col1 - col0, row1 - row0)
        if facts.rule == "nearest" or z >= facts.exact_zoom:
            value_band = 3 if facts.rule == "weighted" else band
            values = _nearest(src, value_band, minx, maxy, size / TILE)
        else:
            values = _binned(src, window, facts.rule, minx, maxy, size / TILE)
    if not np.isfinite(values).any():
        return None
    with MemoryFile() as memfile, warnings.catch_warnings():
        # a tile is placed by its z/x/y, not by a geotransform
        warnings.simplefilter("ignore", NotGeoreferencedWarning)
        with memfile.open(
            driver="PNG", width=TILE, height=TILE, count=3, dtype="uint8"
        ) as png:
            png.write(encode_codes(values, facts))
        return bytes(memfile.read())


def _nearest(
    src: rasterio.DatasetReader, band: int, minx: float, maxy: float, res: float
) -> np.ndarray:
    """Each pixel takes the cell under its centre, NaN outside the lattice; NaN is
    no data even in a file that declares none (the float64 hot-season composites)."""
    centres = (np.arange(TILE) + 0.5) * res
    mx, my = np.meshgrid(minx + centres, maxy - centres)
    sx, sy = _transformer(_MERCATOR, src.crs).transform(mx, my)
    col, row = ~src.transform * (np.asarray(sx), np.asarray(sy))
    on = np.isfinite(col) & np.isfinite(row)
    col = np.floor(np.where(on, col, -1)).astype(np.int64)
    row = np.floor(np.where(on, row, -1)).astype(np.int64)
    on &= (col >= 0) & (col < src.width) & (row >= 0) & (row < src.height)
    out = np.full((TILE, TILE), np.nan, dtype=np.float64)
    if on.any():
        row0, col0 = int(row[on].min()), int(col[on].min())
        window = Window(
            col0, row0, int(col[on].max()) + 1 - col0, int(row[on].max()) + 1 - row0
        )
        out[on] = src.read(band, window=window)[row[on] - row0, col[on] - col0]
    return out


def _binned(
    src: rasterio.DatasetReader,
    window: Window,
    rule: Rule,
    minx: float,
    maxy: float,
    res: float,
) -> np.ndarray:
    """ADR 0015's block rule: each cell's centre goes to one pixel, which takes the
    max (``peak``), sum ÷ count (``mean``) or Σ(value × w) ÷ Σw (``weighted``,
    the plain mean where Σw = 0) of the cells it holds."""
    bands = src.read(window=window).astype(np.float64)
    value = bands[2] if rule == "weighted" else bands[0]
    rows, cols = np.nonzero(np.isfinite(value))
    transform = src.window_transform(window)
    xs = transform.c + (cols + 0.5) * transform.a
    ys = transform.f + (rows + 0.5) * transform.e
    mx, my = _transformer(src.crs, _MERCATOR).transform(xs, ys)
    px = np.floor((np.asarray(mx) - minx) / res).astype(np.int64)
    py = np.floor((maxy - np.asarray(my)) / res).astype(np.int64)
    inside = (px >= 0) & (px < TILE) & (py >= 0) & (py < TILE)
    pixel = (py * TILE + px)[inside]
    rows, cols = rows[inside], cols[inside]
    pixels = TILE * TILE
    count = np.bincount(pixel, minlength=pixels)
    if rule == "peak":
        out = np.full(pixels, -np.inf)
        np.maximum.at(out, pixel, value[rows, cols])
    else:
        with np.errstate(invalid="ignore", divide="ignore"):
            out = np.bincount(pixel, value[rows, cols], pixels) / count
            if rule == "weighted":
                weights = np.bincount(pixel, bands[1][rows, cols], pixels)
                ratio = np.bincount(pixel, bands[0][rows, cols], pixels) / weights
                out = np.where(weights != 0, ratio, out)
    return np.where(count > 0, out, np.nan).reshape(TILE, TILE)
