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
import io
import json
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.dependencies import get_db_gate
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
_IMMUTABLE_CACHE_CONTROL = "private, max-age=31536000, immutable"
"""A ``succeeded`` result_set never changes, so its values are cached outright
rather than revalidated.

``curated.indicator_result`` is append-only (no ``UPDATE`` exists anywhere) and
each compute mints a fresh ``uuid4`` result_set id, so a cached body can never go
stale — at worst its id stops being offered by the catalog. Revalidation would be
no cheaper than a fetch anyway: ``etagged_json`` serializes and hashes the whole
body before it can compare ``If-None-Match``."""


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


@router.get(
    "/{project_id}/indicator-results/{result_set_id}/values",
    status_code=status.HTTP_200_OK,
    response_model=IndicatorValuesResponse,
)
async def get_indicator_result_values(
    project_id: UUID,
    result_set_id: UUID,
    request: Request,
    include_nulls: Annotated[bool, Query()] = False,
) -> Response:
    """The per-feature numeric values of one computed indicator result_set.

    - 404 ``not_found`` when the project or the result_set doesn't exist (the
      result_set is looked up inside *this* project's DB, so a foreign id 404s).
    - 409 ``pipeline_running`` while a run holds the project DB.

    ``include_nulls=true`` keeps features whose value is NULL (value ``null`` in
    the map) — e.g. a no-GTFS project's transit-distance rows; the default omits
    them so the distribution + scale see only real numbers.
    """
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))

    def _read() -> tuple[IndicatorValuesResponse, str]:
        project_backend = open_project_backend_or_404(request, project_id)
        rsid = IndicatorResultSetId(result_set_id)
        rs = project_backend.indicator_result.get_result_set(rsid)  # → 404 if absent
        values = project_backend.indicator_result.list_values_for_set(
            rsid, include_nulls=include_nulls
        )
        grain = project_backend.indicator_catalog.get(rs.indicator_slug).result_grain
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

    payload, rs_status = await get_db_gate(request).run(
        _read, label="indicator-results:values"
    )
    return etagged_json(
        payload.model_dump(mode="json"),
        request,
        cache_control=(
            _IMMUTABLE_CACHE_CONTROL if rs_status == "succeeded" else _CACHE_CONTROL
        ),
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
