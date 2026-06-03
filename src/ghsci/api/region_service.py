"""Region API orchestration helpers.

The HTTP layer exposes region preview/read operations, but geometry source
resolution remains owned by ``ghsci.roi`` and apply-time feature emission
remains owned by ``RegionLoader``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Literal

import shapely.geometry  # type: ignore[import-untyped]
import shapely.wkb  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field
from pyproj import Geod

from ghsci.api.errors import RegionResolutionError
from ghsci.caching import get_cache
from ghsci.geocoding import GeocodingError, GeocodingService
from ghsci.roi import (
    ROI,
    BoundsSpec,
    FileSpec,
    GeoJSONSpec,
    PlaceSpec,
    ROIError,
    ROISpec,
    WKTSpec,
    resolve_roi,
)
from ghsci.settings.project_config import CRSReference
from ghsci.settings.region import (
    RegionDefinition,
    RegionFromBounds,
    RegionFromFile,
    RegionFromGeoJSON,
    RegionFromPlace,
    RegionFromWKT,
)
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.storage.interfaces.feature import FeatureRow
from ghsci.uploads import ensure_single_file_vector_upload, stage_source_file

_GEOD = Geod(ellps="WGS84")

try:  # pragma: no cover - depends on geopandas engine extras present at runtime
    from pyogrio.errors import (  # type: ignore[import-untyped]
        DataSourceError as _PyogrioDataSourceError,
    )
except Exception:  # pragma: no cover
    _PyogrioDataSourceError = None

try:  # pragma: no cover - fiona is optional in this environment
    from fiona.errors import (  # type: ignore[import-untyped]
        DriverError as _FionaDriverError,
    )
except Exception:  # pragma: no cover
    _FionaDriverError = None


class RegionPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    region: RegionDefinition
    default_source_crs: CRSReference | None = None
    region_buffer_m: float = Field(default=0.0, ge=0.0)
    """Edge-effect-mitigation buffer (metres) — preview the buffered acquisition
    footprint (``0`` = the unbuffered analysis region). Mirrors
    ``ProjectConfig.region_buffer_m``."""
    buffer_crs: CRSReference | None = None
    """Metric CRS the buffer is computed in (typically the project ``metric_crs``).
    ``None`` auto-picks the UTM zone from the region centroid."""
    include_geometry: bool = True
    simplify_tolerance: float | None = Field(default=None, ge=0.0)


class PlaceResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    country_code: str | None = None
    which_result: int | None = None
    osm_type: Literal["node", "way", "relation"] | None = None
    osm_id: int | None = None
    include_geometry: bool = True
    simplify_tolerance: float | None = Field(default=None, ge=0.0)


class RegionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    crs: str = "EPSG:4326"
    bbox: tuple[float, float, float, float]
    centroid: tuple[float, float]
    area_sqkm: float
    provenance: dict[str, Any]
    geometry_geojson: dict[str, Any] | None = None
    preview_hash: str | None = None


class PlaceResolveResponse(RegionSummary):
    display_name: str
    osm_type: str | None = None
    osm_id: int | None = None
    region: dict[str, Any]


class CurrentRegionResponse(RegionSummary):
    feature_id: str
    source_record_ref: str
    name: str | None = None
    valid_from: str
    attributes: dict[str, Any]


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _sha256_canonical(value: Any) -> str:
    """SHA-256 hex of the canonical JSON of ``value`` — the shared identity /
    preview-hash / ETag digest (callers slice it as needed)."""
    return hashlib.sha256(_canonical_json(value).encode()).hexdigest()


def _geodesic_area_sqkm(geom: Any) -> float:
    area_m2, _perimeter_m = _GEOD.geometry_area_perimeter(geom)
    return abs(float(area_m2)) / 1_000_000.0


def _geometry_geojson(
    geom: Any, *, include_geometry: bool, simplify_tolerance: float | None
) -> dict[str, Any] | None:
    if not include_geometry:
        return None
    out = geom
    if simplify_tolerance is not None and simplify_tolerance > 0:
        out = geom.simplify(simplify_tolerance, preserve_topology=True)
    mapped: dict[str, Any] = shapely.geometry.mapping(out)
    return mapped


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _geospatial_read_errors() -> tuple[type[BaseException], ...]:
    errors: list[type[BaseException]] = []
    if _PyogrioDataSourceError is not None:
        errors.append(_PyogrioDataSourceError)
    if _FionaDriverError is not None:
        errors.append(_FionaDriverError)
    return tuple(errors)


def _summary_from_roi(
    roi: ROI,
    *,
    kind: str,
    include_geometry: bool,
    simplify_tolerance: float | None,
    preview_hash: str | None,
) -> RegionSummary:
    centroid = roi.geometry.centroid
    return RegionSummary(
        kind=kind,
        crs=roi.crs,
        bbox=(
            float(roi.geometry.bounds[0]),
            float(roi.geometry.bounds[1]),
            float(roi.geometry.bounds[2]),
            float(roi.geometry.bounds[3]),
        ),
        centroid=(float(centroid.x), float(centroid.y)),
        area_sqkm=_geodesic_area_sqkm(roi.geometry),
        provenance=roi.provenance,
        geometry_geojson=_geometry_geojson(
            roi.geometry,
            include_geometry=include_geometry,
            simplify_tolerance=simplify_tolerance,
        ),
        preview_hash=preview_hash,
    )


def _file_spec_for_preview(
    region: RegionFromFile,
    *,
    default_source_crs: CRSReference | None,
    deployment: Any | None,
) -> tuple[FileSpec, str | None, Path | None]:
    source_crs = (
        region.source_crs
        or (default_source_crs.id if default_source_crs is not None else None)
        or "EPSG:4326"
    )
    path = str(region.path)
    content_sha256: str | None = None
    storage = getattr(deployment, "storage", None)
    uploads_dir = getattr(storage, "uploads_dir", None)
    if uploads_dir is None:
        source_path = Path(path)
        if not source_path.exists():
            raise RegionResolutionError(f"region.path {path!r} does not exist")
        content_sha256 = _sha256_file(source_path)
        return (
            FileSpec(
                path=path,
                layer=region.layer,
                where=region.where,
                source_crs=source_crs,
            ),
            content_sha256,
            None,
        )

    staging_root = Path(tempfile.mkdtemp(prefix="ghsci-region-preview-"))
    try:
        ensure_single_file_vector_upload(path, field_label="region.path")
        staged_path, content_sha256 = stage_source_file(
            path,
            uploads_dir=uploads_dir,
            staging_dir=staging_root,
            max_size_bytes=getattr(storage, "uploads_max_size_bytes", None),
            field_label="region.path",
        )
        return (
            FileSpec(
                path=staged_path,
                layer=region.layer,
                where=region.where,
                source_crs=source_crs,
            ),
            content_sha256,
            staging_root,
        )
    except UnresolvableConfigError as exc:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise RegionResolutionError(str(exc)) from exc


def _spec_from_region(
    region: RegionDefinition,
    *,
    default_source_crs: CRSReference | None,
    deployment: Any | None,
) -> tuple[ROISpec, str | None, Path | None]:
    if isinstance(region, RegionFromBounds):
        return BoundsSpec(bbox=region.bbox), None, None
    if isinstance(region, RegionFromFile):
        return _file_spec_for_preview(
            region, default_source_crs=default_source_crs, deployment=deployment
        )
    if isinstance(region, RegionFromPlace):
        return (
            PlaceSpec(
                query=region.query,
                country_code=region.country_code,
                which_result=region.which_result,
                osm_type=region.osm_type,
                osm_id=region.osm_id,
            ),
            None,
            None,
        )
    if isinstance(region, RegionFromWKT):
        return WKTSpec(wkt=region.wkt, crs=region.crs), None, None
    if isinstance(region, RegionFromGeoJSON):
        return GeoJSONSpec(geojson=region.geojson), None, None
    raise RegionResolutionError(f"unsupported region kind: {type(region).__name__}")


def preview_region(
    request: RegionPreviewRequest,
    *,
    geocoder: GeocodingService | None,
    deployment: Any | None,
) -> RegionSummary:
    staged_dir: Path | None = None
    try:
        spec, content_sha256, staged_dir = _spec_from_region(
            request.region,
            default_source_crs=request.default_source_crs,
            deployment=deployment,
        )
        buffer_crs = request.buffer_crs.id if request.buffer_crs is not None else None
        identity = {
            "region": request.region.model_dump(mode="json"),
            "default_source_crs": (
                request.default_source_crs.model_dump(mode="json")
                if request.default_source_crs is not None
                else None
            ),
            "region_buffer_m": request.region_buffer_m,
            "buffer_crs": buffer_crs,
            "file_content_sha256": content_sha256,
        }
        preview_hash = _sha256_canonical(identity)

        # Memoize the resolved summary on disk. The key folds in the two output-
        # shaping params (geometry inclusion + simplification) since they change
        # the result for the same region, plus a schema version so a geometry/
        # area-logic change on deploy invalidates rather than serving stale
        # shapes. Geocoding inside resolve_roi is *also* cached, so a miss here
        # still won't re-hit Nominatim.
        cache = get_cache("region_preview", deployment)
        cache_key = (
            f"region_preview:v1:{preview_hash}:"
            f"{int(request.include_geometry)}:{request.simplify_tolerance}"
        )
        cached = cache.get(cache_key)
        if cached is not None:
            try:
                return RegionSummary.model_validate(cached)
            except Exception:  # noqa: BLE001 — stale shape → recompute
                pass

        roi = resolve_roi(
            spec,
            geocoder=geocoder if isinstance(spec, PlaceSpec) else None,
            buffer_m=request.region_buffer_m,
            buffer_crs=buffer_crs,
        )
        summary = _summary_from_roi(
            roi,
            kind=request.region.kind,
            include_geometry=request.include_geometry,
            simplify_tolerance=request.simplify_tolerance,
            preview_hash=preview_hash,
        )
        cache.set(cache_key, summary.model_dump(mode="json"))
        return summary
    except RegionResolutionError:
        raise
    except (  # type: ignore[misc]  # mypy can't verify the *splat derives from BaseException
        GeocodingError,
        ROIError,
        RuntimeError,
        ValueError,
        FileNotFoundError,
        OSError,
        *_geospatial_read_errors(),
    ) as exc:
        raise RegionResolutionError(str(exc)) from exc
    finally:
        if staged_dir is not None:
            shutil.rmtree(staged_dir, ignore_errors=True)


def resolve_place(
    request: PlaceResolveRequest,
    *,
    geocoder: GeocodingService,
) -> PlaceResolveResponse:
    try:
        spec = PlaceSpec(
            query=request.query,
            country_code=request.country_code,
            which_result=request.which_result,
            osm_type=request.osm_type,
            osm_id=request.osm_id,
        )
        identity = request.model_dump(mode="json")
        preview_hash = _sha256_canonical(identity)
        roi = resolve_roi(spec, geocoder=geocoder)
        summary = _summary_from_roi(
            roi,
            kind="place",
            include_geometry=request.include_geometry,
            simplify_tolerance=request.simplify_tolerance,
            preview_hash=preview_hash,
        )
        return PlaceResolveResponse(
            **summary.model_dump(mode="python"),
            display_name=str(roi.provenance.get("display_name") or request.query),
            osm_type=roi.provenance.get("osm_type"),
            osm_id=roi.provenance.get("osm_id"),
            region={
                "kind": "place",
                "query": request.query,
                "country_code": request.country_code,
                "osm_type": roi.provenance.get("osm_type"),
                "osm_id": roi.provenance.get("osm_id"),
            },
        )
    except (GeocodingError, ROIError, ValueError, FileNotFoundError, OSError) as exc:
        raise RegionResolutionError(str(exc)) from exc


def current_region_response(
    row: FeatureRow,
    *,
    include_geometry: bool,
) -> CurrentRegionResponse:
    geom = shapely.wkb.loads(bytes.fromhex(row.geometry_wkb_hex))
    roi = ROI(
        geometry=geom,
        crs="EPSG:4326",
        provenance=dict(row.attributes_json),
    )
    summary = _summary_from_roi(
        roi,
        kind=str(row.attributes_json.get("kind") or "region"),
        include_geometry=include_geometry,
        simplify_tolerance=None,
        preview_hash=None,
    )
    return CurrentRegionResponse(
        **summary.model_dump(mode="python"),
        feature_id=str(row.id),
        source_record_ref=row.source_record_ref,
        name=row.name,
        valid_from=row.valid_from.isoformat(),
        attributes=row.attributes_json,
    )


def response_etag(payload: dict[str, Any]) -> str:
    return '"' + _sha256_canonical(payload)[:32] + '"'
