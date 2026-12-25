"""``GET /api/v1/projects/{project_id}/indicators`` — the catalog listing,
``GET …/city-summary`` — the city's whole-city figures, and ``GET …/area-summary`` —
the same for each custom area.

The catalog listing joins the unified indicator catalog with this project's
computed status. Indicator computation itself is launched through the workflow
surface (`POST /workflows`); the former ``POST …/indicators/run`` is gone.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Request, Response, status

from ghsci.api.area_summary import AreaSummaryResponse, area_summary
from ghsci.api.city_summary import (
    CitySummaryResponse,
    city_figures,
    heat_window_of,
    region_result_set,
    region_value,
)
from ghsci.api.dependencies import ProjectConfigRepoDep, get_control_plane, get_db_gate
from ghsci.api.indicator_service import IndicatorListResponse, build_indicator_list
from ghsci.api.openapi import problem_responses
from ghsci.api.project_db import (
    ensure_project_readable,
    open_project_backend_or_404,
    project_db_locked,
)
from ghsci.api.vocabulary import LocaleDep
from ghsci.i18n import BASE_LOCALE
from ghsci.indicators.access_views import published_walk_rules
from ghsci.indicators.methodology import result_set_methodology
from ghsci.indicators.metrics import (
    ProjectMetric,
    ProjectMetricsResponse,
    published_metrics,
)
from ghsci.spatial.reporting_scope import reporting_scope_feature_ids
from ghsci.storage.ids import FeatureId, IndicatorResultSetId, ProjectId
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.project_config import ProjectConfigRepository

router = APIRouter(prefix="/api/v1/projects", tags=["indicators"])


@router.get("/{project_id}/metrics", responses={200: {"model": ProjectMetricsResponse}})
async def list_project_metrics(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
    locale: LocaleDep,
) -> Response:
    """The portal metric catalog (``GET /api/v1/catalog/metrics``, same order and
    copy) with this project's choice for each resolved from its **draft**:
    ``display`` (``shown`` / ``hidden`` / ``off``), the code ``default_display``,
    ``needed_by`` and ``off_reason``. Showing or hiding takes effect at once;
    switching off stops the computation at the next run. A key the draft names
    that no metric has is ignored here (the run rejects it). Reads the global
    database and the registry only, never the project's own."""
    from ghsci.api.vocabulary import localized_metrics
    from ghsci.indicators.display import resolve_display

    def _build() -> ProjectMetricsResponse:
        pid = ProjectId(project_id)
        repo.get_project(pid)  # → 404 not_found if absent
        indicators = (repo.get_draft(pid) or {}).get("indicators")
        display = indicators.get("display") if isinstance(indicators, dict) else None
        choices = display if isinstance(display, dict) else {}
        resolved = resolve_display(
            {k: v for k, v in choices.items() if isinstance(v, str)}, strict=False
        )
        return ProjectMetricsResponse(
            items=[
                ProjectMetric(
                    **metric.model_dump(),
                    display=resolved[metric.key].display,
                    needed_by=resolved[metric.key].needed_by,
                    off_reason=resolved[metric.key].off_reason,
                )
                for metric in localized_metrics(published_metrics(), locale)
            ]
        )

    body = await get_db_gate(request).run(_build, label="indicators:metrics")
    return Response(
        content=body.model_dump_json(),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{project_id}/indicators", status_code=status.HTTP_200_OK)
async def list_indicators(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> IndicatorListResponse:
    """The project's indicator catalog joined with computed status.

    The catalog is the in-process indicator registry, so the list is ALWAYS
    readable — including while an indicator run holds the project DB. ``computed``
    reflects a current succeeded result_set under the last ingest's travel mode;
    that status is read from the (per-project) DB only when no run is in flight.
    During a run the DB is locked, so ``computed`` reads ``false`` and the run's
    live task progress conveys status instead — the listing never 409s (reading
    the catalog must not depend on the compute being idle)."""

    def _build() -> IndicatorListResponse:
        pid = ProjectId(project_id)
        plane = get_control_plane(request)
        locked = project_db_locked(request, project_id)
        return build_indicator_list(
            project_id=pid,
            repo=repo,
            control_plane=plane,
            project_backend_factory=(
                None
                if locked
                else lambda: open_project_backend_or_404(request, project_id)
            ),
        )

    return await get_db_gate(request).run(_build, label="indicators:list")


@router.get(
    "/{project_id}/city-summary",
    status_code=status.HTTP_200_OK,
    responses=problem_responses(409),
)
async def get_city_summary(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
    locale: LocaleDep,
) -> CitySummaryResponse:
    """The city's whole-city figures: every published region result at the
    analysis region, with the 25-city reference the report draws it against
    (see ``ghsci.api.city_summary``). Empty before the first indicator run.

    - 404 ``not_found`` for an unknown project.
    - 409 ``pipeline_running`` while a run holds the project DB.
    """
    ensure_project_readable(request, project_id)

    def _build() -> CitySummaryResponse:
        backend = open_project_backend_or_404(request, project_id)
        scope = reporting_scope_feature_ids(backend, "region")
        return _city_summary(request, repo, project_id, backend, scope, locale)

    return await get_db_gate(request).run(_build, label="indicators:city-summary")


@router.get(
    "/{project_id}/area-summary",
    status_code=status.HTTP_200_OK,
    responses=problem_responses(409),
)
async def get_area_summary(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> AreaSummaryResponse:
    """Every custom area with its published figures, as GeoJSON (see
    ``ghsci.api.area_summary``). Empty for a project without areas.

    - 404 ``not_found`` for an unknown project.
    - 409 ``pipeline_running`` while a run holds the project DB.
    """
    ensure_project_readable(request, project_id)

    def _build() -> AreaSummaryResponse:
        backend = open_project_backend_or_404(request, project_id)
        listing = _listing(request, repo, project_id, backend)

        def values_for(rsid: UUID) -> dict[FeatureId, float | None]:
            # ``backend`` is ``Any`` (open_project_backend_or_404), so name the
            # port's return type here instead of returning Any.
            values: dict[FeatureId, float | None] = (
                backend.indicator_result.list_values_for_set(IndicatorResultSetId(rsid))
            )
            return values

        region_population_set_id = region_result_set(listing.items, "region_population")
        region_population = region_value(
            listing.items,
            values_for,
            reporting_scope_feature_ids(backend, "region"),
            "region_population",
        )
        return area_summary(
            listing.items,
            values_for,
            backend.feature.list_current_features_geojson(
                feature_type_slug="custom_area"
            ),
            region_population=region_population,
            methodology=result_set_methodology(
                region_population_set_id, backend.indicator_result.get_result_set
            ),
        )

    return await get_db_gate(request).run(_build, label="indicators:area-summary")


def _city_summary(
    request: Request,
    repo: ProjectConfigRepository,
    project_id: UUID,
    backend: ProjectBackend,
    scope: set[FeatureId] | None,
    locale: str = BASE_LOCALE,
) -> CitySummaryResponse:
    listing = _listing(request, repo, project_id, backend)
    return city_figures(
        listing.items,
        lambda rsid: backend.indicator_result.list_values_for_set(
            IndicatorResultSetId(rsid)
        ),
        scope,
        listing.methodology,
        locale,
        heat_window_of(
            backend.feature.list_current_features(feature_type_slug="heat_season")
        ),
        published_walk_rules(
            backend.indicator_result.current_succeeded_sets_by_slug(
                network_mode=listing.network_mode
            )
        ),
    )


def _listing(
    request: Request,
    repo: ProjectConfigRepository,
    project_id: UUID,
    backend: ProjectBackend,
) -> IndicatorListResponse:
    return build_indicator_list(
        project_id=ProjectId(project_id),
        repo=repo,
        control_plane=get_control_plane(request),
        project_backend_factory=lambda: backend,
    )


__all__ = ["router"]
