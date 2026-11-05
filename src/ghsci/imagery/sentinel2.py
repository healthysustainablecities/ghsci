"""Sentinel-2 L2A: searching a period's scenes, and a pass as normalised differences."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import numpy as np

from ghsci.imagery import stac
from ghsci.imagery.composite import (
    SCL_EXCLUDED,
    Layers,
    clear_pixels,
    normalised_difference,
    reflectance,
)
from ghsci.imagery.read import Grid, read_band, read_onto

if TYPE_CHECKING:
    from ghsci.caching import Cache


#: Passes read at once. Measured on Earth Search: on a 10 MB/s link the download stops
#: gaining about here, and a composite's other sources keep ``DEFAULT_READS``.
MAX_READS = 32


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


def index_pass(
    grid: Grid,
    indices: Sequence[tuple[str, str]],
    excluded: frozenset[int] = SCL_EXCLUDED,
    *,
    blocks: Cache | None = None,
) -> Callable[[list[dict[str, Any]]], Layers | None]:
    """A function from a pass to one layer per ``(a, b)`` of ``indices``, the assets
    of ``(a - b) / (a + b)``, on ``grid``; ``None`` for a pass with no clear pixel.

    A pass observes a pixel once, however many of its tiles hold it: the pixel comes
    from the tile that sees most of the grid clear. The classification is read first
    (kilobytes, against megabytes for a band) and says which blocks of the bands hold a
    pixel to use: a cloudy block, or one the pass already has, is not downloaded, and
    nor is one in ``blocks`` (``ghsci.imagery.read.block_store``).
    """
    assets = {asset for pair in indices for asset in pair}

    def scene(tiles: list[dict[str, Any]]) -> Layers | None:
        # nearest (read_onto's default): scene classes must not blend
        clear = [
            clear_pixels(read_onto(tile["assets"]["scl"]["href"], grid), excluded)
            for tile in tiles
        ]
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
            dn = {
                asset: read_band(
                    tile["assets"][asset]["href"], grid, new, blocks=blocks
                ).astype(np.float64)
                for asset in assets
            }
            for k, (a, b) in enumerate(indices):
                observed = new & (dn[a] > 0) & (dn[b] > 0)
                index = normalised_difference(
                    reflectance(tile, a, dn[a]), reflectance(tile, b, dn[b])
                )
                values[k][observed] = index[observed]
                usable[k] |= observed
        return None if unseen.all() else list(zip(values, usable, strict=True))

    return scene
