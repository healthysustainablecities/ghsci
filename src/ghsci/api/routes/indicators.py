"""``GET /api/v1/projects/{project_id}/indicators`` — the catalog listing.

One read-only route: the unified indicator catalog joined with this project's
computed status. Indicator computation itself is launched through the workflow
surface (`POST /workflows`); the former ``POST …/indicators/run`` is gone.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Request, status

from ghsci.api.dependencies import ProjectConfigRepoDep, get_db_gate
from ghsci.api.indicator_service import IndicatorListResponse, build_indicator_list
from ghsci.api.project_db import open_project_backend_or_404, project_db_locked
from ghsci.storage.ids import ProjectId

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


__all__ = ["router"]
