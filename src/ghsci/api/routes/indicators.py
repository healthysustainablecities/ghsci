"""``GET /api/v1/projects/{project_id}/indicators`` — the catalog listing,
``GET …/city-summary`` — the city's whole-city figures, and ``GET …/city-card``
— the same figures as a shareable card.

The catalog listing joins the unified indicator catalog with this project's
computed status. Indicator computation itself is launched through the workflow
surface (`POST /workflows`); the former ``POST …/indicators/run`` is gone.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

import shapely.geometry
from fastapi import APIRouter, Query, Request, Response, status

from ghsci.api.city_summary import CitySummaryResponse, city_figures
from ghsci.api.dependencies import ProjectConfigRepoDep, get_db_gate
from ghsci.api.errors import PipelineRunningError
from ghsci.api.indicator_service import IndicatorListResponse, build_indicator_list
from ghsci.api.openapi import content
from ghsci.api.project_db import open_project_backend_or_404, project_db_locked
from ghsci.indicators.metrics import published_metrics
from ghsci.indicators.reporting_scope import reporting_scope_feature_ids
from ghsci.reports.card import card_view, outline_svg, render_card
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import FeatureId, IndicatorResultSetId, ProjectId
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.project_config import ProjectConfigRepository

router = APIRouter(prefix="/api/v1/projects", tags=["indicators"])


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
        plane = getattr(request.app.state, "control_plane", None)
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


@router.get("/{project_id}/city-summary", status_code=status.HTTP_200_OK)
async def get_city_summary(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> CitySummaryResponse:
    """The city's whole-city figures: every published region result at the
    analysis region, with the 25-city reference the report draws it against
    (see ``ghsci.api.city_summary``). Empty before the first indicator run.

    - 404 ``not_found`` for an unknown project.
    - 409 ``pipeline_running`` while a run holds the project DB.
    """
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))

    def _build() -> CitySummaryResponse:
        backend = open_project_backend_or_404(request, project_id)
        scope = reporting_scope_feature_ids(backend, "region")
        return _city_summary(request, repo, project_id, backend, scope)

    return await get_db_gate(request).run(_build, label="indicators:city-summary")


@router.get(
    "/{project_id}/city-card",
    status_code=status.HTTP_200_OK,
    response_class=Response,
    responses={200: content("image/png", "application/pdf", binary=True)},
)
async def get_city_card(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
    fmt: Annotated[Literal["png", "pdf"], Query(alias="format")] = "png",
) -> Response:
    """The city's shareable card (``ghsci.reports.card``): the city summary's
    headline figures and the study area's outline, as PNG or PDF.

    - 404 ``not_found`` for an unknown project, or one with no whole-city
      results yet.
    - 409 ``pipeline_running`` while a run holds the project DB.
    """
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))

    def _render() -> Response:
        backend = open_project_backend_or_404(request, project_id)
        scope = reporting_scope_feature_ids(backend, "region")
        summary = _city_summary(request, repo, project_id, backend, scope)
        if not summary.figures:
            raise NotFoundError(
                "no whole-city results to put on a card yet",
                context={"project_id": str(project_id)},
            )
        pid = ProjectId(project_id)
        project = repo.get_project(pid)
        view = card_view(
            name=project.name,
            country=_country_name(repo.get_draft(pid)),
            values={figure.slug: figure.value for figure in summary.figures},
            labels={
                grain.slug: metric.label
                for metric in published_metrics()
                for grain in metric.grains
                if grain.grain == "region"
            },
            computed_at=summary.computed_at,
        )
        region = next(
            (
                shapely.geometry.shape(row.geometry)
                for row in backend.feature.list_current_features_geojson(
                    feature_type_slug="region"
                )
                if scope is None or row.id in scope
            ),
            None,
        )
        content = render_card(view, outline_svg(region) if region else None, fmt)
        return Response(
            content=content,
            media_type="image/png" if fmt == "png" else "application/pdf",
            headers={
                "Content-Disposition": (
                    f'inline; filename="{project.codename}-city-card.{fmt}"'
                )
            },
        )

    return await get_db_gate(request).run(_render, label="indicators:city-card")


def _city_summary(
    request: Request,
    repo: ProjectConfigRepository,
    project_id: UUID,
    backend: ProjectBackend,
    scope: set[FeatureId] | None,
) -> CitySummaryResponse:
    listing = build_indicator_list(
        project_id=ProjectId(project_id),
        repo=repo,
        control_plane=getattr(request.app.state, "control_plane", None),
        project_backend_factory=lambda: backend,
    )
    return city_figures(
        listing.items,
        lambda rsid: backend.indicator_result.list_values_for_set(
            IndicatorResultSetId(rsid)
        ),
        scope,
        listing.methodology,
    )


def _country_name(draft: dict[str, Any] | None) -> str | None:
    """The settings' country, by its English name (Babel's CLDR names)."""
    from babel import Locale

    country = (draft or {}).get("country")
    code = country.get("code") if isinstance(country, dict) else None
    return Locale("en").territories.get(code) if isinstance(code, str) else None


__all__ = ["router"]
