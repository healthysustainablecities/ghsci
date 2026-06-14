"""Shared region-geometry helpers for loaders that derive an AOI bbox.

Extracted from ``OsmLoader`` so other loaders (e.g. ``RasterGridLoader``'s
population auto-fetch) can reuse the same region -> bbox logic without
duplicating it. RegionLoader stores geometry in EPSG:4326 (the v1 invariant),
so the bounds returned here are already lon/lat.
"""

from __future__ import annotations

from typing import Any


def _selected_region_feature(
    region_result: Any, *, prefer_buffered: bool = True
) -> Any:
    from ghsci.loaders.builtins.region import (
        REGION_BUFFERED_SOURCE_RECORD_REF,
        REGION_SOURCE_RECORD_REF,
    )

    features = list(getattr(region_result.batch, "features", []) or [])
    by_ref = {f.source_record_ref: f for f in features}
    order = (
        (REGION_BUFFERED_SOURCE_RECORD_REF, REGION_SOURCE_RECORD_REF)
        if prefer_buffered
        else (REGION_SOURCE_RECORD_REF, REGION_BUFFERED_SOURCE_RECORD_REF)
    )
    return next((by_ref[ref] for ref in order if ref in by_ref), None)


def region_aoi_bbox(
    region_result: Any,
    *,
    prefer_buffered: bool = True,
) -> tuple[float, float, float, float] | None:
    """``(min_lon, min_lat, max_lon, max_lat)`` of the resolved region, or
    ``None`` when no region feature is present.

    ``prefer_buffered`` selects which region the bbox is taken from when a
    buffer is configured (RegionLoader emits ``project_region_buffered`` only
    then):

    - ``True`` (acquisition loaders — OSM/network): prefer the buffered
      acquisition region so the fetched/clipped data covers the buffered
      network and edges aren't truncated; fall back to the unbuffered region.
    - ``False`` (analysis loaders — population raster): use the unbuffered
      analysis region (``project_region``), matching the region the population
      grid is vectorized against; fall back to the buffered region only if the
      unbuffered one is somehow absent.
    """
    import shapely.wkb

    feat = _selected_region_feature(region_result, prefer_buffered=prefer_buffered)
    if feat is None:
        return None
    geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    minx, miny, maxx, maxy = geom.bounds
    return (float(minx), float(miny), float(maxx), float(maxy))


def region_aoi_country_alpha2(
    region_result: Any,
    *,
    prefer_buffered: bool = False,
) -> str | None:
    """ISO alpha-2 country code carried by the resolved region feature, if any."""

    feat = _selected_region_feature(region_result, prefer_buffered=prefer_buffered)
    if feat is None:
        return None
    attrs = getattr(feat, "attributes_json", None)
    if not isinstance(attrs, dict):
        return None
    code = attrs.get("country_code")
    if not isinstance(code, str):
        return None
    code = code.strip().upper()
    return code if len(code) == 2 and code.isalpha() else None


__all__ = ["region_aoi_bbox", "region_aoi_country_alpha2"]
