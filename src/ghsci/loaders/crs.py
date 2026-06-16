"""Shared CRS equality helper for loader modules.

Loader modules (currently ``OsmLoader`` is the only production
caller; future loaders may join) need to compare CRS strings
produced by different upstream tools
where the *spelling* may differ but the *semantics* match —
``EPSG:4326`` vs ``epsg:4326``, embedded WKT vs authority code,
``OGC:CRS84`` vs ``EPSG:4326`` (same datum, different axis order).

A single helper keeps the equality semantics consistent across
loaders. Each caller passes ``ignore_axis_order`` explicitly so the
choice (raster: strict; OSM vector: axis-order-agnostic) is
visible at the call site rather than baked into the helper.
"""

from __future__ import annotations


def crs_equals(
    a: str | None, b: str | None, *, ignore_axis_order: bool = False
) -> bool:
    """Return True iff ``a`` and ``b`` denote the same CRS.

    - ``None`` on either side: returns ``a == b`` (so ``None == None``
      is True; mixed None/str is False).
    - Otherwise: try ``pyproj.CRS.from_user_input`` on both sides
      and compare via ``CRS.equals``. Falls back to a lowercase
      string-equal check if pyproj can't parse either side.

    ``ignore_axis_order``:
    - ``False`` (default): strict equality. Use this for raster
      pipelines where axis-order is a real correctness concern
      (e.g. rejecting a Mollweide raster paired with cells in a
      CRS whose axis order differs).
    - ``True``: ignore axis-order differences. Use this for OSM
      vector pipelines where the data is canonically lon/lat
      and ``OGC:CRS84`` (lon/lat) and ``EPSG:4326`` (lat/lon)
      should reconcile (``OsmLoader``, the current production
      caller).
    """
    if a is None or b is None:
        return a == b
    try:
        from pyproj import CRS

        return CRS.from_user_input(a).equals(
            CRS.from_user_input(b), ignore_axis_order=ignore_axis_order
        )
    except Exception:
        return a.strip().lower() == b.strip().lower()


__all__ = ["crs_equals"]
