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
from typing import TYPE_CHECKING, Any, Literal

import shapely.wkb
from shapely.geometry.base import BaseGeometry

from ghsci.loaders.result import LoaderRunResult
from ghsci.storage.ids import FeatureId

if TYPE_CHECKING:
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams


def decode_wkb_hex(geometry_wkb_hex: str) -> BaseGeometry:
    """Decode the curated hex-WKB geometry contract to a shapely geometry.
    Single source for the ``shapely.wkb.loads(bytes.fromhex(...))`` idiom that
    was copy-pasted across every loader that reads an upstream feature's
    geometry."""
    return shapely.wkb.loads(bytes.fromhex(geometry_wkb_hex))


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
    return decode_wkb_hex(feat.geometry_wkb_hex)


def run_metric_crs(region_result: LoaderRunResult, *, loader_name: str) -> str:
    """The run's metric CRS, which RegionLoader picked from the plain region, checked
    and wrote on it (``metric_crs``)."""
    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    region = region_feature(
        region_result, REGION_SOURCE_RECORD_REF, loader_name=loader_name
    )
    crs = (region.attributes_json or {}).get("metric_crs")
    if crs is None:
        raise ValueError(
            f"{loader_name}: the upstream region feature carries no 'metric_crs'"
        )
    return str(crs)


def grid_cells(grid_result: LoaderRunResult) -> list[Any]:
    """The project grid's cells, in the grid's order."""
    return [
        f for f in grid_result.applied.get("features", []) if f.type_slug == "grid_cell"
    ]


def grid_cell_ids(grid_result: LoaderRunResult) -> list[FeatureId]:
    """The ids of the project grid's cells, in the grid's order."""
    return [FeatureId(cell.id) for cell in grid_cells(grid_result)]


def population_by_cell(grid_result: LoaderRunResult) -> dict[Any, float]:
    """The people of each cell, from the grid's ``population_total`` layer, by cell
    id; a cell whose value is null is left out."""
    people = grid_result.applied["grid_layers"]["population_total"]
    return {fid: value for fid, value in people.items() if value is not None}


def grid_raster(grid_result: LoaderRunResult, *, owner: str) -> RasterGridLoaderParams:
    """The population raster the project's grid read in this apply: its validated
    parameters (``source_path``, ``band``). The grid loader checked the file and the
    band against each other when it ran."""
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams

    params = RasterGridLoaderParams.model_validate(grid_result.params)
    if params.source_path is None:
        raise ValueError(
            f"{owner} reads the population raster the grid read; the grid's run "
            "names none"
        )
    return params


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


# ---------------------------------------------------------------------------
# Region AOI helpers (buffered-vs-unbuffered selection).
#
# NOTE: these read ``region_result.batch.features`` (the staged batch), a
# DIFFERENT source from ``region_feature`` above which reads
# ``region_result.applied['features']`` (the post-write rows). Both are kept —
# the bbox/country helpers run during a loader's own pass (batch available)
# while ``region_feature`` needs the canonical applied ``.id``. Do not collapse
# the two reads.
# ---------------------------------------------------------------------------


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


def region_aoi_polygon(
    region_result: Any,
    *,
    prefer_buffered: bool = True,
    margin_m: float = 0.0,
) -> Any | None:
    """The resolved region's polygon (grown by ``margin_m`` metres), or ``None`` when
    no region feature is present. See :func:`region_aoi_bbox` for ``prefer_buffered``."""
    feat = _selected_region_feature(region_result, prefer_buffered=prefer_buffered)
    if feat is None:
        return None
    geometry = decode_wkb_hex(feat.geometry_wkb_hex)
    if margin_m:
        from ghsci.roi._geometry import buffer_polygon

        geometry = buffer_polygon(geometry, margin_m)
    return geometry


def region_aoi_bbox(
    region_result: Any,
    *,
    prefer_buffered: bool = True,
    margin_m: float = 0.0,
) -> tuple[float, float, float, float] | None:
    """``(min_lon, min_lat, max_lon, max_lat)`` of the resolved region, or
    ``None`` when no region feature is present.

    ``prefer_buffered`` selects which region the bbox is taken from when a
    buffer is configured (RegionLoader emits ``project_region_buffered`` only
    then):

    - ``True`` (acquisition loaders — OSM/network): prefer the buffered
      acquisition region so the fetched/clipped data covers the buffered
      network and edges aren't truncated; fall back to the unbuffered region.
    - ``False`` (analysis/reporting scope): use the unbuffered analysis region
      (``project_region``); fall back to the buffered region only if the
      unbuffered one is somehow absent.
    """
    geometry = region_aoi_polygon(
        region_result, prefer_buffered=prefer_buffered, margin_m=margin_m
    )
    if geometry is None:
        return None
    minx, miny, maxx, maxy = geometry.bounds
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


__all__ = [
    "decode_wkb_hex",
    "grid_cells",
    "grid_raster",
    "population_by_cell",
    "region_aoi_bbox",
    "region_aoi_country_alpha2",
    "region_aoi_polygon",
    "region_feature",
    "region_polygon",
    "require_osm_asset",
    "run_metric_crs",
]
