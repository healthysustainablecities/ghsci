"""Shared geometry helpers for builtin loaders.

The general reproject is the same three lines (cached pyproj Transformer +
``shapely.ops.transform`` + a same-CRS short-circuit) in every loader that moves
geometry between the storage CRS (EPSG:4326) and the network's metric CRS. It
lives here once so the CRS semantics can't drift between the population / sample
/ accessibility paths that must agree.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import shapely.ops


@lru_cache(maxsize=64)
def _transformer(src_crs: str, dst_crs: str) -> Any:
    """Return a (cached) pyproj Transformer for the CRS pair.

    ``Transformer.from_crs`` is expensive (PROJ pipeline construction); the
    hot loops (per-destination / per-sample-point reprojection) hit the same
    handful of CRS pairs tens of thousands of times per apply, so cache the
    Transformer per pair instead of rebuilding it per geometry."""
    from pyproj import Transformer

    return Transformer.from_crs(src_crs, dst_crs, always_xy=True)


def reproject(geom: Any, *, src_crs: str, dst_crs: str) -> Any:
    """Reproject a shapely geometry from ``src_crs`` to ``dst_crs``.

    No-op (returns the input) when the two CRS strings are equal. Cheap to
    call repeatedly — the Transformer is cached per CRS pair."""
    if src_crs == dst_crs:
        return geom
    return shapely.ops.transform(_transformer(src_crs, dst_crs).transform, geom)
