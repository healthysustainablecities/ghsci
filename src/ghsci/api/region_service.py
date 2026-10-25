"""Region API orchestration helpers.

The HTTP layer exposes region preview/read operations, but geometry source
resolution remains owned by ``ghsci.roi`` and apply-time feature emission
remains owned by ``RegionLoader``.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any, Literal

import shapely.geometry
import shapely.wkb
from pydantic import BaseModel, ConfigDict, Field
from pyproj import Geod

from ghsci._hashing import canonical_digest, sha256_file
from ghsci.api.errors import GeocoderUnavailableError, RegionResolutionError
from ghsci.api.vocabulary import number, translate
from ghsci.bundled_data import resolve_source_locator
from ghsci.caching import get_cache
from ghsci.geocoding import (
    GeocodeCandidate,
    GeocodingError,
    GeocodingService,
    GeocodingUnavailable,
)
from ghsci.i18n import BASE_LOCALE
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
from ghsci.roi._geometry import (
    LEGACY_STUDY_BUFFER_M,
    buffer_polygon,
    geodesic_area_km2,
    geometry_from_geojson,
    resolve_metric_crs,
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
from ghsci.uploads import (
    ensure_single_file_vector_upload,
    stage_source_file,
    user_uploads_root,
)

_GEOD = Geod(ellps="WGS84")

try:  # pragma: no cover - depends on geopandas engine extras present at runtime
    from pyogrio.errors import (
        DataSourceError as _PyogrioDataSourceError,
    )
except Exception:  # pragma: no cover
    _PyogrioDataSourceError = None

try:  # pragma: no cover - fiona is optional in this environment
    from fiona.errors import (
        DriverError as _FionaDriverError,
    )
except Exception:  # pragma: no cover
    _FionaDriverError = None


class RegionPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    region: RegionDefinition
    default_source_crs: CRSReference | None = None
    # The acquisition buffer is part of the region (``region.buffer_m``, default
    # 1600 m) — it rides in the ``region`` payload, so the preview reads it from
    # there and renders the dashed halo. No separate buffer field needed.
    buffer_crs: CRSReference | None = None
    """Metric CRS the buffer is computed in (typically the project ``metric_crs``).
    ``None`` auto-picks the UTM zone from the region centroid."""
    derive_country_code: bool = False
    """When true, reverse-geocode the resolved AOI centroid and include
    ``provenance.country_code`` when the geocoder can identify it."""
    include_geometry: bool = True
    simplify_tolerance: float | None = Field(default=None, ge=0.0)
    grid_size_m: float | None = Field(default=None, gt=0)
    """The draft's ``aggregation.grid_size_m``, so the preview's grid-cell
    estimate matches what data preparation will actually build. ``None`` uses
    the aggregation default (100 m)."""


class PlaceResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    country_code: str | None = None
    which_result: int | None = None
    osm_type: Literal["node", "way", "relation"] | None = None
    osm_id: int | None = None
    include_geometry: bool = True
    simplify_tolerance: float | None = Field(default=None, ge=0.0)
    buffer_m: float = Field(default=LEGACY_STUDY_BUFFER_M, ge=0.0)
    """The acquisition buffer the resolved region will carry, so this response
    describes the SAME footprint ``/regions/preview`` would for the same region.
    Without it a resolve returned an unbuffered ``bbox``/``area_sqkm`` and a null
    ``buffer_geojson`` — a different shape from every other kind, which a client
    cannot reuse as a preview."""


class PlaceSearchRequest(BaseModel):
    """A keystroke-rate place lookup — candidates only, never a resolve."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=3)
    """Three characters minimum: shorter prefixes match half a continent and
    spend the shared 1 req/s geocoder budget for a list nobody can choose from."""
    country_code: str | None = None
    limit: int = Field(default=10, ge=1, le=20)


class PlaceCandidate(BaseModel):
    """One pickable boundary. Carries no geometry: a candidate is chosen, then
    resolved by its OSM pin, and the resolve is what returns the real shape."""

    model_config = ConfigDict(extra="forbid")

    display_name: str
    osm_type: str | None = None
    osm_id: int | None = None
    country_code: str | None = None
    place_type: str | None = None
    bbox: tuple[float, float, float, float] | None = None
    area_sqkm: float | None = None
    """Geodesic area of the SIMPLIFIED search polygon — a disambiguator ("is this
    the municipality or the province?"), accurate to the simplification
    tolerance, not the number the study area is reported as. Same measure as
    ``RegionSummary.boundary_area_sqkm``, so the two agree once resolved."""


class PlaceSearchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[PlaceCandidate] = Field(default_factory=list)
    filtered_out: int = 0
    """Ranked results dropped for having no areal geometry. An empty list with
    ``filtered_out > 0`` means "matches exist but none is a boundary", which
    wants different advice than "no such place" — so it is a field, not a log line."""


class RegionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    crs: str = "EPSG:4326"
    bbox: tuple[float, float, float, float]
    centroid: tuple[float, float]
    area_sqkm: float
    boundary_area_sqkm: float | None = None
    """Geodesic area of the UNBUFFERED analysis boundary, when it is known.

    ``area_sqkm`` describes whatever the map has to frame — the buffered
    acquisition footprint when ``buffer_m > 0`` — which is not the number a
    study area is reported as. Both are kept so a UI can label them apart
    instead of silently quoting the larger one. ``None`` where the caller holds
    only one geometry and cannot say which it is (see ``current_region_response``)."""
    utm_crs: str | None = None
    """The region's UTM zone (``EPSG:326##`` north, ``327##`` south), picked from its
    centroid: the projection an empty ``metric_crs`` uses, and the one the Region page
    suggests. A configured projection that cannot measure the region true to scale is
    refused at run time with the same suggestion."""
    provenance: dict[str, Any]
    geometry_geojson: dict[str, Any] | None = None
    buffer_geojson: dict[str, Any] | None = None
    """The ``region.buffer_m`` acquisition halo (EPSG:4326), or ``None`` when no
    buffer is configured. ``geometry_geojson`` is always the REAL analysis
    boundary; the AOI map depiction draws the boundary solid + this buffer
    dashed. When buffered, ``bbox`` / ``area_sqkm`` describe the buffered
    acquisition footprint (so a map fits the whole AOI)."""
    preview_hash: str | None = None
    estimated_grid_cells: int | None = None
    """Cells a ``metric_regular`` population grid would retain on this region
    (same estimator as the loader's memory guard), at the request's
    ``grid_size_m`` or the 100 m default."""
    grid_cell_warning: str | None = None
    """Set when ``estimated_grid_cells`` exceeds the materialisation ceiling —
    the run would refuse this region+grain combination, so say it at
    configuration time instead of mid-pipeline."""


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


def _grid_estimate(geom: Any, grid_size_m: float | None) -> tuple[int, str | None]:
    """(estimated cells, ceiling warning) for a metric_regular grid on ``geom``.

    Geodesic area/perimeter rather than the loader's metric-CRS measure — the
    difference is far inside the estimator's own safety margin, and the preview
    must not need a CRS pick to answer. The loader's guard stays authoritative.
    The area is ``geodesic_area_km2``'s, which does not depend on ring winding; a
    perimeter is a length and never did."""
    from ghsci.loaders.builtins._grid_allocation import estimate_retained_cells
    from ghsci.settings.aggregation import RegularGridAggregation

    gsize = (
        grid_size_m if grid_size_m is not None else RegularGridAggregation().grid_size_m
    )
    _area_m2, perimeter_m = _GEOD.geometry_area_perimeter(geom)
    estimated = estimate_retained_cells(
        geodesic_area_km2(geom) * 1_000_000.0, abs(float(perimeter_m)), gsize
    )
    return estimated, grid_cell_warning(estimated, gsize)


#: The grid ceiling warning in English; ``ghsci.api.vocabulary`` translates it.
GRID_CELL_WARNING = (
    "At {size} m, this region would have about {cells} cells. "
    "The limit is {limit}, so the run would be refused. "
    "Choose larger cells or a smaller region."
)


def grid_cell_warning(
    estimated: int, grid_size_m: float | None, locale: str = BASE_LOCALE
) -> str | None:
    """The warning for ``estimated`` cells at ``grid_size_m`` (``None``: the 100 m
    default), in ``locale``; ``None`` under the ceiling."""
    from ghsci.loaders.builtins._grid_allocation import MAX_MATERIALIZED_GRID_CELLS
    from ghsci.settings.aggregation import RegularGridAggregation

    if estimated <= MAX_MATERIALIZED_GRID_CELLS:
        return None
    size = (
        grid_size_m if grid_size_m is not None else RegularGridAggregation().grid_size_m
    )
    values = {
        "size": number(locale, size),
        "cells": number(locale, estimated),
        "limit": number(locale, MAX_MATERIALIZED_GRID_CELLS),
    }
    return translate(locale, "region.grid_cell_warning", GRID_CELL_WARNING, values)


def localized_summary(
    summary: RegionSummary, grid_size_m: float | None, locale: str
) -> RegionSummary:
    """``summary`` with its grid warning in ``locale``. The cached summary keeps
    the English, so one cache entry serves every language."""
    if summary.grid_cell_warning is None or summary.estimated_grid_cells is None:
        return summary
    warning = grid_cell_warning(summary.estimated_grid_cells, grid_size_m, locale)
    return summary.model_copy(update={"grid_cell_warning": warning})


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
    buffer_geom: Any | None = None,
    grid_size_m: float | None = None,
    boundary_geom: Any | None = None,
) -> RegionSummary:
    # ``roi.geometry`` is the REAL analysis boundary (drawn solid). ``buffer_geom``
    # (when ``region.buffer_m > 0``) is the acquisition footprint you'll actually
    # fetch data for — so bbox/area describe the buffered footprint, while
    # ``geometry_geojson`` stays the real boundary and ``buffer_geojson`` carries
    # the halo for the AOI map (solid boundary + dashed buffer).
    centroid = roi.geometry.centroid
    extent_geom = buffer_geom if buffer_geom is not None else roi.geometry
    # `boundary_geom` is passed, not inferred from `roi.geometry`: the callers
    # that resolve with `buffer_m=0` know theirs is the analysis boundary, and
    # `current_region_response` — which reads back a stored feature that may be
    # either the region or its buffered twin — honestly passes nothing.
    # The fishnet is built over the acquisition footprint (buffer included), so
    # that is what the cell estimate must measure.
    estimated_cells, grid_warning = _grid_estimate(extent_geom, grid_size_m)
    return RegionSummary(
        kind=kind,
        crs=roi.crs,
        bbox=(
            float(extent_geom.bounds[0]),
            float(extent_geom.bounds[1]),
            float(extent_geom.bounds[2]),
            float(extent_geom.bounds[3]),
        ),
        centroid=(float(centroid.x), float(centroid.y)),
        area_sqkm=geodesic_area_km2(extent_geom),
        boundary_area_sqkm=(
            None if boundary_geom is None else geodesic_area_km2(boundary_geom)
        ),
        utm_crs=resolve_metric_crs(roi.geometry, None),
        provenance=roi.provenance,
        geometry_geojson=_geometry_geojson(
            roi.geometry,
            include_geometry=include_geometry,
            simplify_tolerance=simplify_tolerance,
        ),
        buffer_geojson=(
            None
            if buffer_geom is None
            else _geometry_geojson(
                buffer_geom,
                include_geometry=include_geometry,
                simplify_tolerance=simplify_tolerance,
            )
        ),
        preview_hash=preview_hash,
        estimated_grid_cells=estimated_cells,
        grid_cell_warning=grid_warning,
    )


def _file_spec_for_preview(
    region: RegionFromFile,
    *,
    default_source_crs: CRSReference | None,
    deployment: Any | None,
    owner_id: str | None = None,
) -> tuple[FileSpec, str | None, Path | None]:
    source_crs = (
        region.source_crs
        or (default_source_crs.id if default_source_crs is not None else None)
        or "EPSG:4326"
    )
    try:
        # ``package://`` bundled-asset locator → absolute path (else unchanged),
        # mirroring the apply path's canonicalization.
        path = str(resolve_source_locator(region.path))
    except ValueError as exc:
        raise RegionResolutionError(str(exc)) from exc
    content_sha256: str | None = None
    storage = getattr(deployment, "storage", None)
    uploads_dir = getattr(storage, "uploads_dir", None)
    if uploads_dir is None:
        source_path = Path(path)
        if not source_path.exists():
            raise RegionResolutionError(f"region.path {path!r} does not exist")
        content_sha256 = sha256_file(source_path)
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
        # Same exact-file allowlist as the apply path — the bundled Las
        # Palmas example region lives outside uploads_dir; without this
        # the preview rejects a region the apply accepts.
        from ghsci.bundled_data import example_asset_paths

        staged_path, content_sha256 = stage_source_file(
            path,
            # Per-user root (§6.1): previewing a path copied from another
            # user's tree fails the sandbox here, before any read happens.
            uploads_dir=user_uploads_root(uploads_dir, owner_id),
            staging_dir=staging_root,
            max_size_bytes=getattr(storage, "uploads_max_size_bytes", None),
            field_label="region.path",
            extra_allowed_paths=example_asset_paths(),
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
    owner_id: str | None = None,
) -> tuple[ROISpec, str | None, Path | None]:
    if isinstance(region, RegionFromBounds):
        return BoundsSpec(bbox=region.bbox), None, None
    if isinstance(region, RegionFromFile):
        return _file_spec_for_preview(
            region,
            default_source_crs=default_source_crs,
            deployment=deployment,
            owner_id=owner_id,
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
    owner_id: str | None = None,
) -> RegionSummary:
    staged_dir: Path | None = None
    try:
        spec, content_sha256, staged_dir = _spec_from_region(
            request.region,
            default_source_crs=request.default_source_crs,
            deployment=deployment,
            owner_id=owner_id,
        )
        buffer_crs = request.buffer_crs.id if request.buffer_crs is not None else None
        identity = {
            # ``region.buffer_m`` is part of this dump, so the buffer is already
            # folded into the preview hash.
            "region": request.region.model_dump(mode="json"),
            "default_source_crs": (
                request.default_source_crs.model_dump(mode="json")
                if request.default_source_crs is not None
                else None
            ),
            "buffer_crs": buffer_crs,
            "derive_country_code": request.derive_country_code,
            "file_content_sha256": content_sha256,
        }
        preview_hash = canonical_digest(identity)

        # Memoize the resolved summary on disk. The key folds in the two output-
        # shaping params (geometry inclusion + simplification) since they change
        # the result for the same region, plus a schema version so a geometry/
        # area-logic change on deploy invalidates rather than serving stale
        # shapes. Geocoding inside resolve_roi is *also* cached, so a miss here
        # still won't re-hit Nominatim.
        cache = get_cache("region_preview", deployment)
        cache_key = (
            # v5: the areas no longer depend on ring winding (a v4 entry could
            # hold 0 km² for a two-part region), and the summary carries
            # `utm_crs`. Both fields would validate from a v4 entry, wrong or
            # null — the version segment is the only thing that retires it.
            f"region_preview:v5:{preview_hash}:"
            f"{int(request.include_geometry)}:{request.simplify_tolerance}:"
            f"{request.grid_size_m}"
        )
        cached = cache.get(cache_key)
        if cached is not None:
            try:
                return RegionSummary.model_validate(cached)
            except Exception:  # noqa: BLE001 — stale shape → recompute
                pass

        # Resolve the REAL analysis boundary (buffer_m=0), then derive the buffer
        # halo separately via the same canonical helper RegionLoader uses, so the
        # AOI map can draw the boundary solid + the buffer dashed.
        roi = resolve_roi(
            spec,
            geocoder=geocoder if isinstance(spec, PlaceSpec) else None,
            buffer_m=0,
            buffer_crs=buffer_crs,
        )
        if (
            request.derive_country_code
            and geocoder is not None
            and roi.provenance.get("country_code") is None
        ):
            centroid = roi.geometry.centroid
            country_code = geocoder.reverse_country_code(
                float(centroid.x), float(centroid.y)
            )
            if country_code is not None:
                roi = roi.model_copy(
                    update={
                        "provenance": {
                            **roi.provenance,
                            "country_code": country_code,
                        }
                    }
                )
        buffer_geom = (
            buffer_polygon(roi.geometry, request.region.buffer_m, crs=buffer_crs)
            if request.region.buffer_m > 0
            else None
        )
        summary = _summary_from_roi(
            roi,
            kind=request.region.kind,
            include_geometry=request.include_geometry,
            simplify_tolerance=request.simplify_tolerance,
            preview_hash=preview_hash,
            buffer_geom=buffer_geom,
            grid_size_m=request.grid_size_m,
            boundary_geom=roi.geometry,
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


def _candidate_area_sqkm(candidate: GeocodeCandidate) -> float | None:
    """Area of the candidate's simplified polygon, or ``None`` if unreadable.

    A malformed candidate geometry must not fail the whole list: the picker can
    still show the name, and the authoritative area arrives on resolve."""

    try:
        return geodesic_area_km2(geometry_from_geojson(candidate.geojson_geometry))
    except (ValueError, TypeError):
        return None


def search_places(
    request: PlaceSearchRequest,
    *,
    geocoder: GeocodingService,
) -> PlaceSearchResponse:
    """Ranked areal candidates for a place query.

    Deliberately NOT funnelled into ``RegionResolutionError`` like the rest of
    this module: a picker has to tell "no such place" (a 200 with an empty list)
    from "the geocoder is down" (a 503 the client may retry). Collapsing both
    into one 400 is what left the old editor printing a raw Nominatim URL.
    """

    try:
        found = geocoder.search(
            request.query,
            country_code=request.country_code,
            limit=request.limit,
        )
    except GeocodingUnavailable as exc:
        raise GeocoderUnavailableError(str(exc)) from exc
    except (GeocodingError, ValueError) as exc:
        raise RegionResolutionError(str(exc)) from exc

    return PlaceSearchResponse(
        candidates=[
            PlaceCandidate(
                display_name=candidate.display_name,
                osm_type=candidate.osm_type,
                osm_id=candidate.osm_id,
                country_code=candidate.country_code,
                place_type=candidate.place_type,
                bbox=candidate.bbox,
                area_sqkm=_candidate_area_sqkm(candidate),
            )
            for candidate in found.candidates
        ],
        filtered_out=found.filtered_out,
    )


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
        preview_hash = canonical_digest(identity)
        roi = resolve_roi(spec, geocoder=geocoder)
        # Derive the halo exactly as `preview_region` does, so a resolve and a
        # preview of the same region agree field for field — that equivalence is
        # what lets a client reuse this response instead of asking twice.
        # `crs=None` auto-picks the UTM zone from the centroid, preview's default.
        buffer_geom = (
            buffer_polygon(roi.geometry, request.buffer_m, crs=None)
            if request.buffer_m > 0
            else None
        )
        summary = _summary_from_roi(
            roi,
            kind="place",
            include_geometry=request.include_geometry,
            simplify_tolerance=request.simplify_tolerance,
            preview_hash=preview_hash,
            buffer_geom=buffer_geom,
            boundary_geom=roi.geometry,
        )
        return PlaceResolveResponse(
            **summary.model_dump(mode="python"),
            display_name=str(roi.provenance.get("display_name") or request.query),
            osm_type=roi.provenance.get("osm_type"),
            osm_id=roi.provenance.get("osm_id"),
            region={
                "kind": "place",
                "query": request.query,
                "country_code": roi.provenance.get("country_code")
                or request.country_code,
                "osm_type": roi.provenance.get("osm_type"),
                "osm_id": roi.provenance.get("osm_id"),
                "buffer_m": request.buffer_m,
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
