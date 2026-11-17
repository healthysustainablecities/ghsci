"""Sentinel-2 L2A: searching a period's scenes, and a pass as normalised differences."""

from __future__ import annotations

import contextlib
import math
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache, partial
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt
from rasterio.warp import transform_bounds
from rasterio.windows import Window

from ghsci.imagery import stac
from ghsci.imagery.composite import (
    SCL_EXCLUDED,
    Layers,
    clear_pixels,
    normalised_difference,
    reflectance,
)
from ghsci.imagery.read import (
    Grid,
    pixels_from,
    read_band,
    read_onto,
    read_window,
)

if TYPE_CHECKING:
    from ghsci.caching import Cache


#: Passes read at once. Measured on Earth Search: on a 10 MB/s link the download stops
#: gaining about here, and a composite's other sources keep ``DEFAULT_READS``. Measured
#: again with a pass reading its files together (Turin at 40 m, 2026-11-17): 69 s at
#: 16, 42 to 53 s at 32, 74 s at 64.
MAX_READS = 32

#: The files a reading thread may hold open, and those left to the rest of the process.
#: A thread was measured at four: its connection, the two ends of the pipe curl wakes it
#: by, and a connection to the block store while it asks it (Turin at 40 m: 489 open
#: with 119 threads). Every thread and the rest come to 896: under the 1,024 past which
#: ``select`` cannot watch a file, so more passes at once need another look here.
_FILES_A_READER = 6
_FILES_FOR_THE_REST = 128


def _readers() -> int:
    """How many threads read for a build: four for each pass read at once, fewer where
    the process may not hold their files open. More is asked for first: a macOS shell
    starts a process with 256 and lets it take more. Out of files a read fails and is
    tried again, and the build crawls."""
    most = 4 * MAX_READS
    try:
        import resource
    except ImportError:  # Windows: it has no such limit
        return most
    unlimited = resource.RLIM_INFINITY
    need = most * _FILES_A_READER + _FILES_FOR_THE_REST
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft != unlimited and soft < need:
        # refused above what the system gives any process: then what there is, is it
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(
                resource.RLIMIT_NOFILE,
                (need if hard == unlimited else min(need, hard), hard),
            )
        soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    if soft == unlimited:
        return most
    return max(1, min(most, (soft - _FILES_FOR_THE_REST) // _FILES_A_READER))


def search(
    stac_url: str,
    collection: str,
    bbox: tuple[float, ...],
    start: str,
    end: str,
    max_scene_cloud_pct: float,
) -> list[dict[str, Any]]:
    """The scenes sensed from ``start`` to ``end`` (ISO dates) under the cloud limit
    over the whole tile, by id."""
    body = {
        "collections": [collection],
        "bbox": list(bbox),
        "datetime": f"{start}T00:00:00Z/{end}T00:00:00Z",
        "query": {"eo:cloud_cover": {"lt": max_scene_cloud_pct}},
        "limit": 200,
    }
    items = stac.search(f"{stac_url.rstrip('/')}/search", body, timeout_s=120)
    return sorted(items, key=lambda item: str(item["id"]))


def passes(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """``items`` by satellite pass (their datatake), in the order each was first met:
    one pass over a place shows up once per tile, and the tiles of a grid overlap."""
    tiles: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        take = item["properties"].get("s2:datatake_id", item["id"])
        tiles.setdefault(str(take), []).append(item)
    return list(tiles.values())


def _lattice(item: dict[str, Any], res: float) -> tuple[str, float, float, int, int]:
    """A tile's pixels of ``res``: its CRS, its top-left corner (west, north), and its
    height and width. From the scene classification: every asset of a tile shares the
    corner."""
    scl = item["assets"]["scl"]
    for field in ("proj:transform", "proj:shape"):
        if field not in scl:
            raise ValueError(f"{item['id']}: the scene classification has no {field}")
    size, _, west, _, _, north = scl["proj:transform"][:6]
    height, width = (math.ceil(n * size / res) for n in scl["proj:shape"])
    return stac.item_crs(item), float(west), float(north), height, width


def covering_grid(
    items: list[dict[str, Any]], bounds: tuple[float, float, float, float], res: float
) -> Grid:
    """The grid of ``res`` over ``bounds`` (EPSG:4326) on the pixels most of ``items``
    have: in the CRS most carry, on the corner most of those share. A tile's corner is
    a multiple of 20 m, not of 40 m, so tiles of one zone can sit half a pixel apart; a
    tie goes to the smaller offsets, east first."""
    crs = Counter(stac.item_crs(item) for item in items).most_common(1)[0][0]
    corners = Counter(
        (west % res, north % res)
        for tile_crs, west, north, _, _ in (_lattice(item, res) for item in items)
        if tile_crs == crs
    )
    most = max(corners.values())
    corner = min(c for c, n in corners.items() if n == most)
    return Grid.covering(crs, transform_bounds("EPSG:4326", crs, *bounds), res, corner)


def _level(item: dict[str, Any], asset: str, res: float) -> int | None:
    """The smaller copy of ``asset`` whose pixels are ``res``: none for the band's own
    pixels, the first for twice them, the second for four times."""
    transform = item["assets"][asset].get("proj:transform")
    if transform is None:
        raise ValueError(f"{item['id']}: {asset} has no proj:transform")
    own = float(transform[0])
    levels: dict[float, int | None] = {1.0: None, 2.0: 0, 4.0: 1}
    if res / own not in levels:
        raise ValueError(
            f"{item['id']}: {asset} is kept at {own:g} m, and a grid of {res:g} m "
            "reads pixels of 1, 2 or 4 times that"
        )
    return levels[res / own]


def _pass(
    grid: Grid,
    indices: Sequence[tuple[str, str]],
    see: Callable[[dict[str, Any]], npt.NDArray[np.bool_]],
    read: Callable[[dict[str, Any], str, npt.NDArray[np.bool_]], npt.NDArray[Any]],
) -> Callable[[list[dict[str, Any]]], Layers | None]:
    """A function from a pass to one layer per ``(a, b)`` of ``indices``: ``see`` gives
    the grid's pixels a tile sees clear, ``read`` an asset's digital numbers on the
    grid, right where its last argument is true.

    A pass observes a pixel once, however many of its tiles hold it: the pixel comes
    from the tile that sees most of the grid clear. Its tiles are seen together, and
    so are the assets of a tile read: with a thread for each (``_readers``), each waits
    on the network, not on the others.
    """
    # in one order every time, so a pass that cannot be read fails the same way
    assets = sorted({asset for pair in indices for asset in pair})
    # Kept from pass to pass, and ended when the function returned is let go: a thread
    # keeps its connection, so a pass opens none and its first bytes come at full speed.
    pool = ThreadPoolExecutor(_readers())

    def band(
        tile: dict[str, Any], new: npt.NDArray[np.bool_], asset: str
    ) -> npt.NDArray[np.float64]:
        return read(tile, asset, new).astype(np.float64)

    def scene(tiles: list[dict[str, Any]]) -> Layers | None:
        # map gives results in the order asked, so no value depends on which came first
        clear = list(pool.map(see, tiles))
        by_clear_pixels = sorted(
            zip(clear, tiles, strict=True),
            key=lambda pair: (-np.count_nonzero(pair[0]), str(pair[1]["id"])),
        )
        values = [np.full(grid.shape, np.nan) for _ in indices]
        usable = [np.zeros(grid.shape, bool) for _ in indices]
        unseen = np.ones(grid.shape, bool)
        for seen, tile in by_clear_pixels:
            new = seen & unseen
            if not new.any():
                continue
            unseen &= ~seen
            dn = dict(
                zip(assets, pool.map(partial(band, tile, new), assets), strict=True)
            )
            for k, (a, b) in enumerate(indices):
                observed = new & (dn[a] > 0) & (dn[b] > 0)
                index = normalised_difference(
                    reflectance(tile, a, dn[a]), reflectance(tile, b, dn[b])
                )
                values[k][observed] = index[observed]
                usable[k] |= observed
        return None if unseen.all() else list(zip(values, usable, strict=True))

    return scene


def index_pass(
    grid: Grid,
    indices: Sequence[tuple[str, str]],
    excluded: frozenset[int] = SCL_EXCLUDED,
    *,
    blocks: Cache | None = None,
) -> Callable[[list[dict[str, Any]]], Layers | None]:
    """A function from a pass to one layer per ``(a, b)`` of ``indices``, the assets
    of ``(a - b) / (a + b)``, on ``grid``; ``None`` for a pass with no clear pixel.

    The classification is warped onto the grid and read first (kilobytes, against
    megabytes for a band); it says which blocks of the bands hold a pixel to use: a
    cloudy block, or one the pass already has, is not downloaded, and nor is one in
    ``blocks`` (``ghsci.imagery.read.block_store``). A band off the grid's pixels is
    warped whole.
    """
    return _pass(
        grid,
        indices,
        # nearest (read_onto's default): scene classes must not blend
        lambda tile: clear_pixels(
            read_onto(tile["assets"]["scl"]["href"], grid), excluded
        ),
        lambda tile, asset, new: read_band(
            tile["assets"][asset]["href"], grid, new, blocks=blocks
        ),
    )


def index_pass_on_tiles(
    grid: Grid,
    indices: Sequence[tuple[str, str]],
    excluded: frozenset[int] = SCL_EXCLUDED,
    *,
    blocks: Cache | None = None,
) -> Callable[[list[dict[str, Any]]], Layers | None]:
    """``index_pass``, each tile read on its own pixels and nothing warped remotely.

    A band is read as the copy the file keeps at the grid's pixel size (its own pixels,
    or its average over 2 or 4 of them each way), block by block through ``blocks``,
    and so is the classification, on its own pixels. Both move onto the grid in memory
    by ``pixels_from``, the same pixel for the mask and for the values. A grid pixel is
    clear only when every classification pixel under it is.
    """
    shape = grid.shape
    working_out = threading.Lock()

    # A tile's answer serves every pass. Kept for the build, beside what the passes
    # hold: a byte a grid pixel for each tile, and nine for a tile of another zone.
    @lru_cache(maxsize=16)
    def taken(
        lattice: tuple[str, float, float, int, int], scl_m: float
    ) -> tuple[npt.NDArray[np.int32], npt.NDArray[np.int32], Any, Window] | None:
        """Per grid pixel, its row and column in the tile's window; which grid pixels
        the tile holds; the window (tile pixels of ``grid.res``). None: it holds none."""
        crs, west, north, height, width = lattice
        rows, cols = pixels_from(grid, crs, west, north)
        inside = (rows >= 0) & (rows < height) & (cols >= 0) & (cols < width)
        if not inside.any():
            return None
        r = np.broadcast_to(rows, shape)[inside]
        c = np.broadcast_to(cols, shape)[inside]
        # whole classification pixels: it matters only when they are coarser (10 m)
        step = max(1, round(scl_m / grid.res))
        r0, c0 = int(r.min()) // step * step, int(c.min()) // step * step
        r1 = -(-(int(r.max()) + 1) // step) * step
        c1 = -(-(int(c.max()) + 1) // step) * step
        return rows - r0, cols - c0, inside, Window(c0, r0, c1 - c0, r1 - r0)

    def window_of(tile: dict[str, Any]) -> tuple[Any, float]:
        """What ``taken`` says of the tile, and the classification pixels along the
        side of one grid pixel."""
        lattice = _lattice(tile, grid.res)  # first: it names a tile with no corner
        scl_m = float(tile["assets"]["scl"]["proj:transform"][0])
        # passes that ask together: one works the answer out, the others find it.
        # ponytail: one lock for every tile; a lock per tile if first passes wait on it
        with working_out:
            found = taken(lattice, scl_m)
        return found, grid.res / scl_m

    def see(tile: dict[str, Any]) -> npt.NDArray[np.bool_]:
        seen = np.zeros(shape, bool)
        found, per = window_of(tile)
        if found is None:
            return seen
        rows, cols, inside, win = found
        on_scl = (win.col_off, win.row_off, win.width, win.height)
        scl = read_window(
            tile["assets"]["scl"]["href"],
            Window(*(round(v * per) for v in on_scl)),
            blocks=blocks,
        )
        clear = clear_pixels(scl, excluded)
        if per >= 1:  # every class under the pixel
            n = round(per)
            clear = clear.reshape(win.height, n, win.width, n).all(axis=(1, 3))
        else:  # the one class over it
            n = round(1 / per)
            clear = clear.repeat(n, 0).repeat(n, 1)
        seen[inside] = clear[
            np.broadcast_to(rows, shape)[inside], np.broadcast_to(cols, shape)[inside]
        ]
        return seen

    def read(
        tile: dict[str, Any], asset: str, new: npt.NDArray[np.bool_]
    ) -> npt.NDArray[Any]:
        rows, cols, _, win = window_of(tile)[0]  # ``new`` is within what ``see`` gave
        r, c = np.broadcast_to(rows, shape)[new], np.broadcast_to(cols, shape)[new]
        wanted = np.zeros((win.height, win.width), bool)
        wanted[r, c] = True
        dn = read_window(
            tile["assets"][asset]["href"],
            win,
            wanted,
            level=_level(tile, asset, grid.res),
            blocks=blocks,
        )
        # ponytail: index arrays for every tile; slices for tiles on the grid's own
        # pixels if 10 m builds ever need the speed
        out = np.zeros(shape, dn.dtype)
        out[new] = dn[r, c]
        return out

    return _pass(grid, indices, see, read)
