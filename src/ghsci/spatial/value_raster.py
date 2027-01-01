"""A lattice raster served as 24-bit value tiles (ADR 0027).

The files hold the facts (``raster_facts``); a tile is the integer code of each pixel's
value in an RGB PNG (``encode_codes``). Below ``exact_zoom`` a pixel holds the block
rule's value over the cells whose centres fall in it; from ``exact_zoom`` up, and for
composites at every zoom, it holds the value of the one cell under it.
"""

from __future__ import annotations

import math
import warnings
from pathlib import Path
from typing import Literal, NamedTuple

import numpy as np
import rasterio
from pydantic import BaseModel
from pyproj import CRS, Proj
from rasterio.crs import CRS as RioCRS
from rasterio.errors import NotGeoreferencedWarning
from rasterio.io import MemoryFile
from rasterio.transform import Affine
from rasterio.windows import Window, from_bounds

from ghsci.distributions import percentile_sample
from ghsci.spatial.geo import MERCATOR_HALF, transformer
from ghsci.spatial.grid_file import read_grid_file

Rule = Literal["peak", "mean", "weighted", "nearest"]

TILE = 256
TOP_CODE = 2**24 - 1
_MERCATOR = "EPSG:3857"
# cells sampled along each axis to find the narrowest one in Web Mercator
_ZOOM_SAMPLES = 65
# pixel corners along each axis that the client's transform is fitted to
_FRAME_SAMPLES = 9
# a client within this share of a cell of the lattice keeps the lattice's transform
_FRAME_TOLERANCE = 1e-4


class RasterFiles(NamedTuple):
    """What one layer is drawn from. A composite is one band of its file. A grid layer
    (ADR 0028) is band 1 of ``value``, drawn where ``scope`` is 1 and weighted by band 1
    of ``people``: files on the same squares, the two layers named by their digest for
    the grid ``grid``."""

    value: Path
    band: int = 1
    rule: Rule = "nearest"
    scope: Path | None = None
    people: Path | None = None
    grid: str | None = None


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


def raster_facts(files: RasterFiles) -> RasterFacts | None:
    """The facts of the values that draw; ``None`` when there is none. Raises
    ``OSError`` when a grid layer's file does not hold what its digest names: a tile
    reads a part of the file, so only here can it be checked."""
    if files.grid is not None:
        for layer in filter(None, (files.value, files.people)):
            read_grid_file(layer, files.grid, layer.stem)
    with rasterio.open(files.value) as src:
        # float32, as the codes are; only the finite values are widened, by
        # ``percentile_sample``, whose quantiles are float64's
        values = _drawn(src, files).astype(np.float32, copy=False)
        finite = values[np.isfinite(values)]
        if finite.size == 0:
            return None
        vmin, vmax = float(finite.min()), float(finite.max())
        exact = _exact_zoom(src.crs, src.transform, src.width, src.height)
        with warnings.catch_warnings():
            # proj4js reads PROJ strings only; ``_client_transform`` makes up for
            # the datum the string drops
            warnings.simplefilter("ignore", UserWarning)
            proj4 = CRS.from_user_input(src.crs.to_wkt()).to_proj4()
        return RasterFacts(
            vmin=vmin,
            step=(vmax - vmin) / (TOP_CODE - 1) if vmax > vmin else 1.0,
            rule=files.rule,
            crs=proj4,
            transform=_client_transform(src, proj4),
            width=src.width,
            height=src.height,
            bounds=transformer(src.crs, "EPSG:4326").transform_bounds(*src.bounds),
            exact_zoom=exact,
            minzoom=0,
            maxzoom=exact + 2,
            percentiles=percentile_sample(finite),
        )


def _client_transform(src: rasterio.DatasetReader, proj4: str) -> list[float]:
    """Pixel to the coordinates a client computes from ``proj4`` alone.

    A PROJ string names the lattice's projection and ellipsoid, not its datum, so a
    client that projects a longitude and latitude with it lands where the datum
    would put the same numbers: 125 m off in the British grid at London. The tiles
    are placed by ``transformer``, which knows the datum. Over a city the two differ
    by an affine map to millimetres (5.5 mm at most on the 60 km lattices measured),
    so the transform is fitted to the client's coordinates. A lattice whose string
    loses nothing keeps its own transform."""
    cols, rows = np.meshgrid(
        np.linspace(0, src.width, _FRAME_SAMPLES),
        np.linspace(0, src.height, _FRAME_SAMPLES),
    )
    a, b, c, d, e, f = list(src.transform)[:6]
    x, y = a * cols + b * rows + c, d * cols + e * rows + f
    px, py = Proj(proj4)(*transformer(src.crs, "EPSG:4326").transform(x, y))
    cell = min(math.hypot(a, d), math.hypot(b, e))
    if np.hypot(px - x, py - y).max() < cell * _FRAME_TOLERANCE:
        return [a, b, c, d, e, f]
    pixels = np.column_stack([cols.ravel(), rows.ravel(), np.ones(cols.size)])
    theirs = np.column_stack([px.ravel(), py.ravel()])
    fit = np.linalg.lstsq(pixels, theirs, rcond=None)[0]
    return [*map(float, fit[:, 0]), *map(float, fit[:, 1])]


def _drawn(
    src: rasterio.DatasetReader, files: RasterFiles, window: Window | None = None
) -> np.ndarray:
    """The values in ``window`` of ``src``, the open ``files.value``; NaN off scope."""
    values: np.ndarray = src.read(files.band, window=window)
    if files.scope is None:
        return values
    with rasterio.open(files.scope) as scope:
        values[scope.read(1, window=window) != 1] = np.nan
    return values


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
    mx, my = transformer(crs, _MERCATOR).transform(xs, ys)
    # corner grids are (col, row); neighbours along each axis are cell edges
    along_rows = np.hypot(np.diff(mx, axis=1), np.diff(my, axis=1))
    along_cols = np.hypot(np.diff(mx, axis=0), np.diff(my, axis=0))
    narrowest = float(min(along_rows.min(), along_cols.min()))
    zoom = 0
    while 2 * MERCATOR_HALF / (TILE * 2**zoom) >= narrowest:
        zoom += 1
    return zoom


def encode_codes(values: np.ndarray, facts: RasterFacts) -> np.ndarray:
    """The RGB bytes, shape ``(3, h, w)``, of each value's code: ``floor((value -
    vmin) / step + 0.5) + 1`` of its float32, and 0 for no data. The client gives a
    class break its code by the same rule (``codeOf``), so a cell whose value is the
    break is in the class above it."""
    # float32 arithmetic would lose codes
    values = values.astype(np.float32).astype(np.float64)
    finite = np.isfinite(values)
    scaled = np.where(finite, (values - facts.vmin) / facts.step, 0.0)
    codes = np.where(finite, np.clip(np.floor(scaled + 0.5) + 1, 1, TOP_CODE), 0)
    codes = codes.astype(np.uint32)
    return np.stack([codes >> 16, (codes >> 8) & 255, codes & 255]).astype(np.uint8)


def render_tile(
    files: RasterFiles, facts: RasterFacts, z: int, x: int, y: int
) -> bytes | None:
    """The PNG of tile ``z/x/y``; ``None`` when no pixel holds a value."""
    size = 2 * MERCATOR_HALF / 2**z
    minx, maxy = -MERCATOR_HALF + x * size, MERCATOR_HALF - y * size
    tile_bounds = (minx, maxy - size, minx + size, maxy)
    with rasterio.open(files.value) as src:
        footprint = transformer(_MERCATOR, src.crs).transform_bounds(*tile_bounds)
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
        if files.rule == "nearest" or z >= facts.exact_zoom:
            values = _nearest(src, files, minx, maxy, size / TILE)
        else:
            values = _binned(src, files, window, minx, maxy, size / TILE)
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
    src: rasterio.DatasetReader,
    files: RasterFiles,
    minx: float,
    maxy: float,
    res: float,
) -> np.ndarray:
    """Each pixel takes the cell under its centre, NaN outside the lattice; NaN is
    no data even in a file that declares none (the float64 hot-season composites)."""
    centres = (np.arange(TILE) + 0.5) * res
    mx, my = np.meshgrid(minx + centres, maxy - centres)
    sx, sy = transformer(_MERCATOR, src.crs).transform(mx, my)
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
        out[on] = _drawn(src, files, window)[row[on] - row0, col[on] - col0]
    return out


def _binned(
    src: rasterio.DatasetReader,
    files: RasterFiles,
    window: Window,
    minx: float,
    maxy: float,
    res: float,
) -> np.ndarray:
    """ADR 0015's block rule: each cell's centre goes to one pixel, which takes the
    max (``peak``), sum ÷ count (``mean``) or Σ(value × w) ÷ Σw (``weighted``,
    the plain mean where Σw = 0) of the cells it holds. A cell with no population
    weighs 0."""
    value = _drawn(src, files, window)
    rows, cols = np.nonzero(np.isfinite(value))
    transform = src.window_transform(window)
    xs = transform.c + (cols + 0.5) * transform.a
    ys = transform.f + (rows + 0.5) * transform.e
    mx, my = transformer(src.crs, _MERCATOR).transform(xs, ys)
    px = np.floor((np.asarray(mx) - minx) / res).astype(np.int64)
    py = np.floor((maxy - np.asarray(my)) / res).astype(np.int64)
    inside = (px >= 0) & (px < TILE) & (py >= 0) & (py < TILE)
    pixel = (py * TILE + px)[inside]
    rows, cols = rows[inside], cols[inside]
    pixels = TILE * TILE
    count = np.bincount(pixel, minlength=pixels)
    cells = value[rows, cols]
    if files.rule == "peak":
        out = np.full(pixels, -np.inf)
        np.maximum.at(out, pixel, cells)
    else:
        with np.errstate(invalid="ignore", divide="ignore"):
            out = np.bincount(pixel, cells, pixels) / count
            if files.people is not None:
                with rasterio.open(files.people) as people:
                    weight = np.nan_to_num(people.read(1, window=window)[rows, cols])
                weights = np.bincount(pixel, weight, pixels)
                ratio = np.bincount(pixel, cells * weight, pixels) / weights
                out = np.where(weights != 0, ratio, out)
    return np.where(count > 0, out, np.nan).reshape(TILE, TILE)
