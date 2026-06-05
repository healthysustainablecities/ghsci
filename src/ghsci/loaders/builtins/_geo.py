"""Shared geometry helpers for builtin loaders.

The general reproject is the same three lines (cached pyproj Transformer +
``shapely.ops.transform`` + a same-CRS short-circuit) in every loader that moves
geometry between the storage CRS (EPSG:4326) and the network's metric CRS. It
lives here once so the CRS semantics can't drift between the population / sample
/ accessibility paths that must agree.
"""

from __future__ import annotations

from typing import Any

import shapely.ops  # type: ignore[import-untyped]


def reproject(geom: Any, *, src_crs: str, dst_crs: str) -> Any:
    """Reproject a shapely geometry from ``src_crs`` to ``dst_crs``.

    No-op (returns the input) when the two CRS strings are equal. Cheap to call
    repeatedly — pyproj caches the Transformer."""
    if src_crs == dst_crs:
        return geom
    from pyproj import Transformer

    transformer = Transformer.from_crs(src_crs, dst_crs, always_xy=True)
    return shapely.ops.transform(transformer.transform, geom)
