"""Sentinel-2 L2A: searching a period's scenes, and a scene as normalised differences."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from ghsci.imagery import stac
from ghsci.imagery.composite import (
    SCL_EXCLUDED,
    Layers,
    clear_pixels,
    normalised_difference,
    reflectance,
)
from ghsci.imagery.read import Grid, read_onto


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


def index_scene(
    grid: Grid,
    indices: Sequence[tuple[str, str]],
    excluded: frozenset[int] = SCL_EXCLUDED,
) -> Callable[[dict[str, Any]], Layers | None]:
    """A function from a scene to one layer per ``(a, b)`` of ``indices``, the assets
    of ``(a - b) / (a + b)``, on ``grid``; ``None`` for a scene with no clear pixel."""

    def scene(item: dict[str, Any]) -> Layers | None:
        assets = item["assets"]
        # nearest (read_onto's default): scene classes must not blend
        clear = clear_pixels(read_onto(assets["scl"]["href"], grid), excluded)
        if not clear.any():
            return None
        dn = {
            asset: read_onto(assets[asset]["href"], grid).astype(np.float64)
            for asset in {asset for pair in indices for asset in pair}
        }
        return [
            (
                normalised_difference(
                    reflectance(item, a, dn[a]), reflectance(item, b, dn[b])
                ),
                clear & (dn[a] > 0) & (dn[b] > 0),
            )
            for a, b in indices
        ]

    return scene
