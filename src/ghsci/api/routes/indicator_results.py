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

import bisect
import csv
import io
import json
import math
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.attribution import credit_links, published_credits
from ghsci.api.dependencies import get_db_gate
from ghsci.api.distributions import class_totals, percentile_sample
from ghsci.api.errors import PipelineRunningError
from ghsci.api.etag import etagged_json
from ghsci.api.map_generation import resolve_current_map_generation
from ghsci.api.openapi import content, problem_responses
from ghsci.api.pagination import (
    InvalidCursorError,
    PageToken,
    decode_cursor,
    encode_cursor,
    link_next,
)
from ghsci.api.project_db import (
    assert_not_busy,
    open_project_backend_or_404,
    project_db_locked,
)
from ghsci.indicators.methodology import recorded_methodology
from ghsci.indicators.reporting_scope import reporting_scope_feature_ids
from ghsci.storage.ids import FeatureId, IndicatorResultSetId, ProjectId
from ghsci.storage.interfaces.backend import ProjectBackend

router = APIRouter(prefix="/api/v1/projects", tags=["indicator-results"])

_CACHE_CONTROL = "private, max-age=0, must-revalidate"

#: The most values one page of ``/values`` holds, and the page it answers when
#: the request names none. The values are numbers, not records, so the page is
#: the drawing feed's feature cap rather than the record lists' 200: a result
#: set that fitted the unpaged answer this route gave before still arrives whole.
MAX_VALUES_PAGE = 50_000

_MAX_BREAKS = 16
"""More breaks than a legend draws: the web map classes into nine at most."""

_POPULATION_ATTRIBUTE = "population_total"
"""The people a class's share is of: each cell's whole population, as the map's
tiles carry it, not the region-overlap weight a city figure uses."""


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


def _reporting_scope_memoized(
    request: Request,
    project_id: UUID,
    project_backend: ProjectBackend,
    grain: str,
) -> set[FeatureId] | None:
    """``reporting_scope_feature_ids``, memoized per built map generation.

    The scope is a pure function of (project, grain, published features) and does
    NOT depend on the indicator — yet it was recomputed on every read, once per
    metric the user clicks, under the global DuckDB lock.

    Two layers fix that, and both are needed. The scope read itself is now a
    single id-only, type-filtered closure query (see
    ``reporting_scope_feature_ids``); before that it materialized every feature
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
        return reporting_scope_feature_ids(project_backend, grain)

    cache: dict[tuple[str, str], tuple[str, set[FeatureId] | None]] = (
        request.app.state.reporting_scope_cache
    )
    key = (str(project_id), grain)
    cached = cache.get(key)
    if cached is not None and cached[0] == generation.version:
        return cached[1]
    scope = reporting_scope_feature_ids(project_backend, grain)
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
    """Number of features in this page's ``values`` (after the ``include_nulls``
    filter)."""
    values: dict[str, float | None]
    """``feature_id`` (UUID string) → ``value_numeric``, in feature-id order."""
    next_page_token: str | None = None
    """The next page's token; null on the last page."""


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


class IndicatorValueClassesResponse(BaseModel):
    """The cells and people in each class of a classed map, for its legend."""

    model_config = ConfigDict(extra="forbid")

    result_set_id: UUID
    indicator_slug: str
    grain: str
    breaks: list[float]
    """The breaks counted at, as asked: ``len(breaks) + 1`` classes, low to high."""
    cells: list[int]
    """Features in each class. A value at a break is in the class above it."""
    population: list[float] | None
    """``population_total`` summed over each class's features; ``None`` when the
    grain has no population."""


def _checked_breaks(breaks: list[float]) -> list[float]:
    """The breaks of one classification, or 422: finite, strictly increasing and
    few. Anything else divides no map into classes."""
    if len(breaks) > _MAX_BREAKS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"at most {_MAX_BREAKS} breaks",
        )
    if not all(math.isfinite(b) for b in breaks) or any(
        later <= earlier for earlier, later in zip(breaks, breaks[1:], strict=False)
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="breaks must be finite and strictly increasing",
        )
    return breaks


@router.get(
    "/{project_id}/indicator-results/{result_set_id}/values",
    status_code=status.HTTP_200_OK,
    response_model=IndicatorValuesResponse
    | IndicatorValueSummaryResponse
    | IndicatorValueClassesResponse,
    responses=problem_responses(409, 422),
)
async def get_indicator_result_values(
    project_id: UUID,
    result_set_id: UUID,
    request: Request,
    include_nulls: Annotated[bool, Query()] = False,
    fmt: Annotated[
        Literal["json", "summary", "classes"], Query(alias="format")
    ] = "json",
    minimum: Annotated[float | None, Query()] = None,
    limit: Annotated[
        int,
        Query(
            ge=1,
            le=MAX_VALUES_PAGE,
            description="The most values this page holds (`format=json` only).",
        ),
    ] = MAX_VALUES_PAGE,
    page_token: PageToken = None,
    breaks: Annotated[list[float] | None, Query()] = None,
) -> Response:
    """The per-feature numeric values of one computed indicator result_set.

    - 404 ``not_found`` when the project or the result_set doesn't exist (the
      result_set is looked up inside *this* project's DB, so a foreign id 404s).
    - 409 ``pipeline_running`` while a run holds the project DB.

    ``include_nulls=true`` keeps features whose value is NULL (value ``null`` in
    the map) — e.g. a no-GTFS project's transit-distance rows; the default omits
    them so the distribution + scale see only real numbers.

    ``format=summary`` returns a bounded 101-quantile distribution for a metric
    already carried by vector tiles. ``format=classes`` counts the same values
    into the classes ``breaks`` divide them into (repeat the parameter, low to
    high; none is one class), with each class's people: the map's legend, which
    the browser classes from the summary. ``minimum`` applies the same inclusive
    display floor to both; it is rejected for ``json``, and ``breaks`` for all
    but ``classes``.

    ``format=json`` pages like every list (``limit``, ``page_token``, ``Link``),
    in feature-id order. The page is cut after the reporting-scope filter, so
    the whole set is read for each page; what the cap bounds is the answer.
    ``limit`` and ``page_token`` are rejected for ``summary`` and ``classes``,
    which have one bounded answer each.
    """
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))

    if fmt != "json" and ("limit" in request.query_params or page_token is not None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="limit and page_token are supported only for format=json",
        )
    after = _values_cursor(page_token) if page_token is not None else None

    if minimum is not None and fmt == "json":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="minimum is supported only for format=summary and format=classes",
        )
    if minimum is not None and not math.isfinite(minimum):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="minimum must be finite",
        )
    if breaks is not None and fmt != "classes":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="breaks is supported only for format=classes",
        )
    cuts = _checked_breaks(breaks or [])

    def _read() -> tuple[
        IndicatorValuesResponse
        | IndicatorValueSummaryResponse
        | IndicatorValueClassesResponse,
        str,
    ]:
        project_backend = open_project_backend_or_404(request, project_id)
        rsid = IndicatorResultSetId(result_set_id)
        rs = project_backend.indicator_result.get_result_set(rsid)  # → 404 if absent
        _reject_compute_intermediate(rs)
        values = project_backend.indicator_result.list_values_for_set(
            rsid, include_nulls=include_nulls
        )
        grain = project_backend.indicator_catalog.get(rs.indicator_slug).result_grain

        if fmt != "json":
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
            shown = {
                fid: float(value)
                for fid, value in scoped.items()
                if value is not None
                and math.isfinite(value)
                and (minimum is None or value >= minimum)
            }
            if fmt == "classes":
                people = project_backend.observation.list_current_values(
                    attribute_key=_POPULATION_ATTRIBUTE, feature_type_slug=grain
                )
                cells, population = class_totals(shown, cuts, people or None)
                return (
                    IndicatorValueClassesResponse(
                        result_set_id=result_set_id,
                        indicator_slug=rs.indicator_slug,
                        grain=grain,
                        breaks=cuts,
                        cells=cells,
                        population=population,
                    ),
                    str(rs.status),
                )
            finite = list(shown.values())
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

        values = _filter_values_to_reporting_scope(
            values,
            request=request,
            project_id=project_id,
            project_backend=project_backend,
            grain=grain,
        )
        ordered = sorted(((str(fid), v) for fid, v in values.items()), key=_by_id)
        if after is not None:
            ordered = ordered[bisect.bisect_right(ordered, after, key=_by_id) :]
        page = dict(ordered[:limit])
        return (
            IndicatorValuesResponse(
                result_set_id=result_set_id,
                indicator_slug=rs.indicator_slug,
                count=len(page),
                values=page,
                next_page_token=(
                    encode_cursor({"after": ordered[limit - 1][0]})
                    if len(ordered) > limit
                    else None
                ),
            ),
            str(rs.status),
        )

    payload, _rs_status = await get_db_gate(request).run(
        _read, label="indicator-results:values"
    )
    response = etagged_json(
        payload.model_dump(mode="json"),
        request,
        # The stored result rows are immutable, but this representation also
        # filters them through the current reporting-region generation. Until
        # that generation is part of the URL identity, the body must revalidate.
        cache_control=_CACHE_CONTROL,
    )
    if isinstance(payload, IndicatorValuesResponse):
        link_next(request, response, payload.next_page_token)
    return response


def _by_id(entry: tuple[str, float | None]) -> str:
    return entry[0]


def _values_cursor(token: str) -> str:
    """The feature id a ``/values`` page token resumes after."""
    after = decode_cursor(token).get("after")
    if not isinstance(after, str):
        raise InvalidCursorError("cursor is not a values position")
    return after


@router.get(
    "/{project_id}/indicator-results/{result_set_id}/export",
    status_code=status.HTTP_200_OK,
    response_class=Response,
    responses={
        200: content("text/csv", "application/geo+json"),
        **problem_responses(409),
    },
)
async def export_indicator_result(
    project_id: UUID,
    result_set_id: UUID,
    request: Request,
    fmt: Annotated[Literal["csv", "geojson"], Query(alias="format")] = "csv",
) -> Response:
    """Download one computed result_set as CSV (``feature_id,value`` plus the
    ``methodology`` it was computed under and the SHA-256 of that methodology's
    rules) or GeoJSON (the values joined onto each feature's geometry, and a
    top-level ``result_set`` member naming the methodology and the software).
    Two results under one methodology label but different rules have different
    ``methodology_sha256``, so the export alone tells them apart.

    Each carries the data's credits (``catalog.attribution``) the way its format
    allows: GeoJSON in a top-level ``attribution`` member, CSV, which has no
    place for them, in a ``Link`` header naming each licence and the project's
    credits as its ``describedby``.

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
        identity = _result_set_identity(rs)
        methodology = identity["methodology"]
        credits = published_credits(request, project_id, project_backend)

        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                ["feature_id", "value", "methodology", "methodology_sha256"]
            )
            label = methodology.get("label") or methodology.get("version")
            digest = methodology.get("policy_sha256") or ""
            for fid, v in values_by_str.items():
                writer.writerow([fid, "" if v is None else v, label, digest])
            return Response(
                content=buf.getvalue(),
                media_type="text/csv",
                headers={
                    "Content-Disposition": f'attachment; filename="{stem}.csv"',
                    "Link": credit_links(credits, project_id),
                },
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
        # Foreign members (RFC 7946 §6.1): readers that do not know them skip them.
        collection = {
            "type": "FeatureCollection",
            "result_set": identity,
            "attribution": [c.model_dump(mode="json") for c in credits],
            "features": features,
        }
        return Response(
            content=json.dumps(collection),
            media_type="application/geo+json",
            headers={"Content-Disposition": f'attachment; filename="{stem}.geojson"'},
        )

    return await get_db_gate(request).run(_export, label="indicator-results:export")


def _result_set_identity(rs: Any) -> dict[str, Any]:
    """What a result set records about the rules and the software it was computed
    with (``IndicatorWorker.run_indicator``; ``recorded_methodology`` for a set
    computed before that record)."""
    lineage = rs.lineage_json or {}
    return {
        "id": str(rs.id),
        "indicator_slug": rs.indicator_slug,
        "code_version": rs.code_version,
        "methodology": recorded_methodology(lineage, rs.parameters_json),
        "software": lineage.get("software"),
    }


__all__ = ["router"]
