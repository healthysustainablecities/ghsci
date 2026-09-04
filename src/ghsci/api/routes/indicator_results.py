"""``/api/v1/projects/{project_id}/indicator-results`` — computed result reads.

The web Results explorer paints a choropleth + distribution from the per-feature
numeric values of a computed indicator. The catalog/status listing
(``/indicators``) deliberately carries no values; this is the one route that
returns them, as a thin wrapper over
``IndicatorResultRepository.list_values_for_set`` (no new storage code).

A ``succeeded`` result_set is immutable (its ``input_fingerprint`` pins its
inputs), so responses are ETag-cached like the layers reads. ``async def``: the
DuckDB reads run through the app-owned DB execution gate (off the loop, bounded).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import struct
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import numpy
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.dependencies import get_db_gate
from ghsci.api.distributions import percentile_sample
from ghsci.api.errors import PipelineRunningError
from ghsci.api.etag import etagged_json
from ghsci.api.map_generation import resolve_current_map_generation
from ghsci.api.project_db import (
    assert_not_busy,
    open_project_backend_or_404,
    project_db_locked,
)
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.storage.ids import FeatureId, IndicatorResultSetId, ProjectId
from ghsci.storage.interfaces.backend import ProjectBackend

router = APIRouter(prefix="/api/v1/projects", tags=["indicator-results"])

_CACHE_CONTROL = "private, max-age=0, must-revalidate"


def _reject_compute_intermediate(rs: Any) -> None:
    """404 a result_set that succeeded without keeping rows.

    Sample-grain result sets are compute intermediates: consumed in memory by
    the grid rollup that follows them, never persisted (see
    ``indicators/_ephemeral.py``). Serving one through this route would return
    ``count: 0`` and a healthy 200 — indistinguishable from an indicator that
    genuinely produced nothing, and the caller would plot the emptiness. The
    portal never asks (its catalog indexes ``PORTAL_GRAINS`` only), so this is
    a guard for direct API use, not a path the UI takes.
    """
    from ghsci.indicators._ephemeral import EPHEMERAL_LINEAGE_KEY
    from ghsci.storage.errors import NotFoundError

    grain = (rs.lineage_json or {}).get(EPHEMERAL_LINEAGE_KEY)
    if grain is None:
        return
    raise NotFoundError(
        f"result_set {rs.id} ({rs.indicator_slug}) is a {grain} compute "
        "intermediate: it was computed and consumed in memory, and holds no "
        "per-feature values to serve. Set GHSCI_PERSIST_SAMPLE_GRAIN=1 and "
        "re-run to keep them."
    )


@router.delete(
    "/{project_id}/indicator-results", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_indicator_results(project_id: UUID, request: Request) -> Response:
    """Delete ALL computed indicator results for one project, keeping its
    ingested features/observations and config. Lets you recompute indicators
    without a full re-ingest (Settings → Maintenance).

    ``204`` on success, ``404`` if the project is unknown, ``409`` if a workflow
    is running. No-op (still ``204``) when the project has no results."""
    backend = request.app.state.backend
    plane = getattr(request.app.state, "control_plane", None)

    def _delete() -> None:
        assert_not_busy(request, project_id)
        backend.delete_indicator_results(ProjectId(project_id))
        # The projection must not keep promising results the storage no longer
        # holds — freshness flips to stale so the next workflow recomputes.
        if plane is not None:
            plane.phase_output.invalidate_current(
                str(project_id),
                "",
                "indicator_computation",
                now=datetime.now(UTC),
                reason="results_deleted",
            )

    await get_db_gate(request).run(_delete, label="indicator-results:delete")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _reporting_scope_feature_ids(
    project_backend: ProjectBackend, grain: str
) -> set[FeatureId] | None:
    """Feature ids publishable for an indicator result grain.

    Indicators may compute with buffered acquisition data to avoid boundary
    effects, but public result surfaces are scoped to the unbuffered analysis
    region. When a project predates the explicit region feature, return ``None``
    so historical tests/fixtures keep their faithful full-result behaviour.
    """
    regions = project_backend.feature.list_current_features(feature_type_slug="region")
    analysis_region = next(
        (r for r in regions if r.source_record_ref == REGION_SOURCE_RECORD_REF), None
    )
    if analysis_region is None:
        return None
    if grain == "region":
        return {analysis_region.id}

    # Ids only, filtered by grain in SQL. The equivalent through
    # ``list_descendants_of`` costs a fabricated RelationshipRow per node plus a
    # second full read of every feature of the grain (which carries geometry and
    # attributes) purely to intersect ids — ~605 MB and ~7 s on a real city
    # project, against ~17 MB and ~375 ms here, and it runs under the DuckDB
    # gate where that cost is multiplied by every concurrent reader.
    return project_backend.feature_relationship.list_descendant_ids_of(
        analysis_region.id,
        relationship_kind="spatial_containment",
        descendant_type_slug=grain,
    )


def _reporting_scope_memoized(
    request: Request,
    project_id: UUID,
    project_backend: ProjectBackend,
    grain: str,
) -> set[FeatureId] | None:
    """``_reporting_scope_feature_ids``, memoized per built map generation.

    The scope is a pure function of (project, grain, published features) and does
    NOT depend on the indicator — yet it was recomputed on every read, once per
    metric the user clicks, under the global DuckDB lock.

    Two layers fix that, and both are needed. The scope read itself is now a
    single id-only, type-filtered closure query (see
    ``_reporting_scope_feature_ids``); before that it materialized every feature
    of the grain plus a row per closure node, which at eight concurrent readers
    (``db_max_concurrent_execution``) meant gigabytes of churn and turned a
    seven-second read into a multi-minute one. Memoizing on top keeps even that
    cheap read off the repeat path.

    Note the cache is populated AFTER the computation, so concurrent cold
    readers all miss and all compute. That stampede is tolerable only because
    the computation is now small; if this read ever grows again, it needs a
    lock, not just a cache.

    Keyed by the map generation: exactly the identity that changes when published
    features change, and already what keys the tile cache. One entry per
    (project, grain), so a new generation replaces its predecessor instead of
    accumulating — the cache is bounded by the project count, not by uptime.

    Nothing is memoized before a first build (``generation is None``): with no
    published generation there is no identity to invalidate against, and features
    may still be arriving.
    """
    generation = resolve_current_map_generation(
        request.app.state.backend,
        getattr(request.app.state, "control_plane", None),
        ProjectId(project_id),
    )
    if generation is None:
        return _reporting_scope_feature_ids(project_backend, grain)

    cache: dict[tuple[str, str], tuple[str, set[FeatureId] | None]] = (
        request.app.state.reporting_scope_cache
    )
    key = (str(project_id), grain)
    cached = cache.get(key)
    if cached is not None and cached[0] == generation.version:
        return cached[1]
    scope = _reporting_scope_feature_ids(project_backend, grain)
    cache[key] = (generation.version, scope)
    return scope


def _reporting_order_memoized(
    request: Request,
    project_id: UUID,
    project_backend: ProjectBackend,
    grain: str,
) -> tuple[str | None, list[FeatureId], bytes, str]:
    """The canonical value-array order for a grain: ``(generation version,
    ids sorted by string form, concatenated uuid16 blob, digest)``.

    This is the contract between ``/indicator-results/feature-ids`` and
    ``?format=arrays`` value payloads: values are positional against exactly
    this id list, so both must derive it identically. Sorted by the UUID's
    string form (equivalently, its bytes — hex is monotone in the bytes), which
    is deterministic across processes and needs no stored state.

    The basis is the reporting scope; a project predating the explicit region
    feature (scope ``None``) falls back to every current feature of the grain,
    mirroring the unfiltered behaviour of the JSON representation.

    Memoized like ``_reporting_scope_memoized`` (same stampede caveat), keyed
    by the built map generation; nothing is memoized before a first build.
    """
    generation = resolve_current_map_generation(
        request.app.state.backend,
        getattr(request.app.state, "control_plane", None),
        ProjectId(project_id),
    )
    version = generation.version if generation is not None else None

    cache: dict[tuple[str, str], tuple[str, list[FeatureId], bytes, str]] = (
        request.app.state.reporting_order_cache
    )
    key = (str(project_id), grain)
    if version is not None:
        cached = cache.get(key)
        if cached is not None and cached[0] == version:
            return cached

    scope = _reporting_scope_memoized(request, project_id, project_backend, grain)
    if scope is None:
        basis = project_backend.feature.list_current_feature_ids(
            feature_type_slug=grain
        )
    else:
        basis = list(scope)
    ids = sorted(basis, key=str)
    blob = b"".join(UUID(str(fid)).bytes for fid in ids)
    digest = hashlib.sha256(blob).hexdigest()[:32]
    if version is not None:
        cache[key] = (version, ids, blob, digest)
    return (version, ids, blob, digest)


def _filter_values_to_reporting_scope(
    values: dict[FeatureId, float | None],
    *,
    request: Request,
    project_id: UUID,
    project_backend: ProjectBackend,
    grain: str,
) -> dict[FeatureId, float | None]:
    allowed = _reporting_scope_memoized(request, project_id, project_backend, grain)
    if allowed is None:
        return values
    return {fid: value for fid, value in values.items() if fid in allowed}


def _framed_octets(header: dict[str, Any], payload: bytes) -> bytes:
    """``u32le header-length + header JSON + payload`` — the binary framing shared
    by ``/feature-ids`` and ``?format=arrays`` (decoded by ``valuesTransport.ts``)."""
    hjson = json.dumps(header, separators=(",", ":")).encode()
    return struct.pack("<I", len(hjson)) + hjson + payload


def _etagged_octets(body: bytes, request: Request, *, cache_control: str) -> Response:
    """ETag/304 for binary bodies — ``etagged_json`` insists on canonical JSON."""
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": cache_control}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(
        content=body, media_type="application/octet-stream", headers=headers
    )


@router.get(
    "/{project_id}/indicator-results/feature-ids",
    status_code=status.HTTP_200_OK,
)
async def get_result_feature_ids(
    project_id: UUID,
    request: Request,
    grain: Annotated[str, Query(max_length=64)],
    v: Annotated[str | None, Query(max_length=128)] = None,
) -> Response:
    """The canonical feature-id order for a grain's value arrays, as binary:
    ``u32le header-length + header JSON {grain, count, digest, generation} +
    count × 16-byte UUIDs`` (sorted by string form).

    Fetched once per (grain, map generation) and addressed with ``?v=<generation
    version>`` so the browser can cache it immutably; per-metric ``?format=arrays``
    payloads then carry only values, positional against this list. ``digest``
    pins the pairing: a values payload whose ``ids_digest`` differs was computed
    against a different generation — refetch this list without the cache.

    - 404 ``not_found`` when the project doesn't exist.
    - 409 ``pipeline_running`` while a run holds the project DB.
    """
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))

    def _read() -> tuple[bytes, str | None]:
        project_backend = open_project_backend_or_404(request, project_id)
        version, ids, blob, digest = _reporting_order_memoized(
            request, project_id, project_backend, grain
        )
        header = {
            "grain": grain,
            "count": len(ids),
            "digest": digest,
            "generation": version,
        }
        return _framed_octets(header, blob), version

    body, version = await get_db_gate(request).run(_read, label="indicator-results:ids")
    # Immutable only when the client addressed the exact current generation —
    # that URL's bytes can then never change (a rebuild mints a new version).
    cache_control = (
        "private, max-age=31536000, immutable"
        if v is not None and v == version
        else _CACHE_CONTROL
    )
    return _etagged_octets(body, request, cache_control=cache_control)


class IndicatorValuesResponse(BaseModel):
    """Per-feature numeric values of one computed indicator result_set."""

    model_config = ConfigDict(extra="forbid")

    result_set_id: UUID
    indicator_slug: str
    count: int
    """Number of features in ``values`` (after the ``include_nulls`` filter)."""
    values: dict[str, float | None]
    """``feature_id`` (UUID string) → ``value_numeric``. The frontend joins these
    onto the layer GeoJSON by feature id to paint a choropleth + distribution."""


class IndicatorValueSummaryResponse(BaseModel):
    """Bounded global distribution for an indicator carried by vector tiles."""

    model_config = ConfigDict(extra="forbid")

    result_set_id: UUID
    indicator_slug: str
    grain: str
    count: int
    finite_count: int
    min: float | None
    max: float | None
    percentiles: list[float]


@router.get(
    "/{project_id}/indicator-results/{result_set_id}/values",
    status_code=status.HTTP_200_OK,
    response_model=IndicatorValuesResponse | IndicatorValueSummaryResponse,
)
async def get_indicator_result_values(
    project_id: UUID,
    result_set_id: UUID,
    request: Request,
    include_nulls: Annotated[bool, Query()] = False,
    fmt: Annotated[
        Literal["json", "arrays", "summary"], Query(alias="format")
    ] = "json",
    minimum: Annotated[float | None, Query()] = None,
) -> Response:
    """The per-feature numeric values of one computed indicator result_set.

    - 404 ``not_found`` when the project or the result_set doesn't exist (the
      result_set is looked up inside *this* project's DB, so a foreign id 404s).
    - 409 ``pipeline_running`` while a run holds the project DB.

    ``include_nulls=true`` keeps features whose value is NULL (value ``null`` in
    the map) — e.g. a no-GTFS project's transit-distance rows; the default omits
    them so the distribution + scale see only real numbers.

    ``format=summary`` returns a bounded 101-quantile distribution for a metric
    already carried by vector tiles. ``minimum`` applies the same inclusive
    display floor before summarising; it is rejected for the other formats.

    ``format=arrays`` returns binary instead of the JSON model: ``u32le
    header-length + header JSON {result_set_id, indicator_slug, grain, count,
    ids_digest, generation} + count × float64le``, positional against the id
    list served by ``/indicator-results/feature-ids`` for the indicator's grain
    (``ids_digest`` pins the pairing). Features with no value (or a NULL one —
    ``include_nulls`` does not apply) are ``NaN``. At metro scale this is what
    keeps a metric switch bounded: a 268k-cell grid costs ~10.5 MB of JSON whose
    uuid keys are resent per metric, against 1.6 MB of floats here.
    """
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))

    if minimum is not None and fmt != "summary":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="minimum is supported only for format=summary",
        )
    if minimum is not None and not math.isfinite(minimum):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="minimum must be finite",
        )

    def _read() -> tuple[
        IndicatorValuesResponse | IndicatorValueSummaryResponse | bytes, str
    ]:
        project_backend = open_project_backend_or_404(request, project_id)
        rsid = IndicatorResultSetId(result_set_id)
        rs = project_backend.indicator_result.get_result_set(rsid)  # → 404 if absent
        _reject_compute_intermediate(rs)
        values = project_backend.indicator_result.list_values_for_set(
            rsid, include_nulls=include_nulls
        )
        grain = project_backend.indicator_catalog.get(rs.indicator_slug).result_grain

        if fmt == "summary":
            reporting_scope = _reporting_scope_memoized(
                request, project_id, project_backend, grain
            )
            scoped = (
                values
                if reporting_scope is None
                else {
                    fid: value
                    for fid, value in values.items()
                    if fid in reporting_scope
                }
            )
            finite = [
                float(value)
                for value in scoped.values()
                if value is not None
                and math.isfinite(value)
                and (minimum is None or value >= minimum)
            ]
            return (
                IndicatorValueSummaryResponse(
                    result_set_id=result_set_id,
                    indicator_slug=rs.indicator_slug,
                    grain=grain,
                    count=(
                        len(reporting_scope)
                        if reporting_scope is not None
                        else len(
                            project_backend.feature.list_current_feature_ids(
                                feature_type_slug=grain
                            )
                        )
                    ),
                    finite_count=len(finite),
                    min=min(finite) if finite else None,
                    max=max(finite) if finite else None,
                    percentiles=percentile_sample(finite),
                ),
                str(rs.status),
            )

        if fmt == "arrays":
            version, ids, _blob, digest = _reporting_order_memoized(
                request, project_id, project_backend, grain
            )
            nan = math.nan
            # ``values`` may hold explicit ``None`` rows (include_nulls=true) —
            # both "no row" and "NULL value" are NaN positionally. numpy packs
            # the column in one pass; ``struct.pack`` with 203k varargs costs
            # ~250 ms per read under the DB gate.
            get = values.get
            column = numpy.fromiter(
                (nan if (v := get(fid)) is None else v for fid in ids),
                dtype=numpy.float64,
                count=len(ids),
            )
            # '<f8' pins little-endian on the wire (no-op copy on LE hosts).
            payload = column.astype("<f8", copy=False).tobytes()
            header = {
                "result_set_id": str(result_set_id),
                "indicator_slug": rs.indicator_slug,
                "grain": grain,
                "count": len(ids),
                "ids_digest": digest,
                "generation": version,
            }
            return _framed_octets(header, payload), str(rs.status)

        values = _filter_values_to_reporting_scope(
            values,
            request=request,
            project_id=project_id,
            project_backend=project_backend,
            grain=grain,
        )
        return (
            IndicatorValuesResponse(
                result_set_id=result_set_id,
                indicator_slug=rs.indicator_slug,
                count=len(values),
                values={str(fid): v for fid, v in values.items()},
            ),
            str(rs.status),
        )

    payload, _rs_status = await get_db_gate(request).run(
        _read, label="indicator-results:values"
    )
    if isinstance(payload, bytes):
        return _etagged_octets(payload, request, cache_control=_CACHE_CONTROL)
    return etagged_json(
        payload.model_dump(mode="json"),
        request,
        # The stored result rows are immutable, but this representation also
        # filters them through the current reporting-region generation. Until
        # that generation is part of the URL identity, the body must revalidate.
        cache_control=_CACHE_CONTROL,
    )


@router.get(
    "/{project_id}/indicator-results/{result_set_id}/export",
    status_code=status.HTTP_200_OK,
)
async def export_indicator_result(
    project_id: UUID,
    result_set_id: UUID,
    request: Request,
    fmt: Annotated[Literal["csv", "geojson"], Query(alias="format")] = "csv",
) -> Response:
    """Download one computed result_set as CSV (``feature_id,value``) or GeoJSON
    (the values joined onto each feature's geometry).

    - 404 ``not_found`` when the project or the result_set doesn't exist.
    - 409 ``pipeline_running`` while a run holds the project DB.

    GeoJSON geometry comes from ``list_current_features_geojson`` for the
    indicator's result grain, which already reprojects ``sample_point`` from the
    network metric CRS to EPSG:4326 — so the export is canonical lon/lat.
    """
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))

    def _export() -> Response:
        project_backend = open_project_backend_or_404(request, project_id)
        rsid = IndicatorResultSetId(result_set_id)
        rs = project_backend.indicator_result.get_result_set(rsid)  # → 404 if absent
        # include_nulls: an export is a faithful dump within the reporting scope —
        # keep NULL-valued analysis-region features.
        values = project_backend.indicator_result.list_values_for_set(
            rsid, include_nulls=True
        )
        grain = project_backend.indicator_catalog.get(rs.indicator_slug).result_grain
        values = _filter_values_to_reporting_scope(
            values,
            request=request,
            project_id=project_id,
            project_backend=project_backend,
            grain=grain,
        )
        values_by_str = {str(fid): v for fid, v in values.items()}
        stem = f"{rs.indicator_slug}_{result_set_id}"

        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["feature_id", "value"])
            for fid, v in values_by_str.items():
                writer.writerow([fid, "" if v is None else v])
            return Response(
                content=buf.getvalue(),
                media_type="text/csv",
                headers={"Content-Disposition": f'attachment; filename="{stem}.csv"'},
            )

        # GeoJSON: join the values onto the result grain's feature geometry.
        rows = project_backend.feature.list_current_features_geojson(
            feature_type_slug=grain
        )
        features: list[dict[str, Any]] = [
            {
                "type": "Feature",
                "id": str(row.id),
                "geometry": row.geometry,
                "properties": {
                    "feature_id": str(row.id),
                    "indicator_slug": rs.indicator_slug,
                    "value": values_by_str.get(str(row.id)),
                },
            }
            for row in rows
            if str(row.id) in values_by_str
        ]
        collection = {"type": "FeatureCollection", "features": features}
        return Response(
            content=json.dumps(collection),
            media_type="application/geo+json",
            headers={"Content-Disposition": f'attachment; filename="{stem}.geojson"'},
        )

    return await get_db_gate(request).run(_export, label="indicator-results:export")


__all__ = ["router"]
