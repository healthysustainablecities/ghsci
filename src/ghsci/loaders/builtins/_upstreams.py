"""Shared accessors for reading upstream ``LoaderRunResult`` outputs.

Every derived loader in the OSM chain (NetworkLoader, PoiLoader,
OpenSpaceLoader, GtfsLoader, …) reaches into two upstreams the same way:
it looks up the AOI polygon emitted by RegionLoader, and it pulls a file
path off the OsmLoader asset. Those two lookups were copy-pasted
(byte-identical apart from the loader name in the error string) across
every consumer; this module is the single source of truth so the
upstream contract is defined once.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import shapely.wkb
from shapely.geometry.base import BaseGeometry

from ghsci.loaders.result import LoaderRunResult


def region_feature(
    region_result: LoaderRunResult, record_ref: str, *, loader_name: str
) -> Any:
    """Return the applied feature row (with ``.id``) emitted by upstream
    RegionLoader under ``record_ref``, from ``result.applied['features']``
    (the post-write rows, so ``.id`` is the canonical feature id).

    Strict match on ``source_record_ref`` — no "single-feature fallback"
    because that would silently pick the wrong region in multi-region
    projects (e.g., upstream emits ``metro_region`` but the caller
    defaults to ``project_region``). Raises ``ValueError`` listing the
    available refs when the feature is absent so a misconfigured
    ``region_record_ref`` fails loud."""
    feats = region_result.applied.get("features", [])
    for feat in feats:
        if feat.source_record_ref == record_ref:
            return feat
    raise ValueError(
        f"{loader_name}: region feature {record_ref!r} not found in "
        f"upstream 'region' loader's results "
        f"(saw {[f.source_record_ref for f in feats]!r}). "
        "Set the loader's region_record_ref parameter to match the "
        "upstream region's source_record_ref."
    )


def region_polygon(
    region_result: LoaderRunResult, record_ref: str, *, loader_name: str
) -> BaseGeometry:
    """Return the AOI polygon emitted by upstream RegionLoader under
    ``record_ref``. Thin wrapper over :func:`region_feature` for the
    consumers (NetworkLoader, PoiLoader, …) that only need the geometry,
    not the feature row."""
    feat = region_feature(region_result, record_ref, loader_name=loader_name)
    return shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))


def require_osm_asset(
    osm_result: LoaderRunResult,
    *,
    kind: Literal["raw", "standardized"],
    loader_name: str,
) -> Path:
    """Return the path of the OsmLoader ``{kind}_asset``, or raise if the
    upstream did not propagate it. NetworkLoader consumes the ``raw`` PBF;
    PoiLoader / OpenSpaceLoader consume the ``standardized`` GeoParquet.
    A ``None`` here means OsmLoader's ``fetch_raw`` / ``standardize`` step
    did not run — it always should, so this is a bug-guard, not a normal
    branch."""
    asset = getattr(osm_result, f"{kind}_asset")
    if asset is None:
        step = "fetch_raw" if kind == "raw" else "standardize"
        raise ValueError(
            f"{loader_name}: upstream 'osm' loader did not propagate a "
            f"{kind}_asset. Verify OsmLoader's {step} step ran "
            "(it always should — file a bug if you see this)."
        )
    return Path(asset.path)


__all__ = ["region_feature", "region_polygon", "require_osm_asset"]
