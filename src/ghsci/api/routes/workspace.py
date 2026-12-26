"""Project workspace capability manifest endpoint."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Request, status
from starlette.responses import Response

from ghsci.api.dependencies import BackendDep, DbGateDep
from ghsci.api.etag import NOT_MODIFIED, PRIVATE_REVALIDATE, etagged_json
from ghsci.api.project_db import (
    blocking_phase_key,
    map_backend_or_none,
    open_project_backend_or_404,
)
from ghsci.api.vocabulary import LocaleDep, localized_layer_names
from ghsci.api.workspace import ProjectWorkspaceManifest, build_workspace_manifest
from ghsci.launch.run_launcher import resolve_paths
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["workspace"])


@router.get(
    "/{project_id}/workspace",
    status_code=status.HTTP_200_OK,
    response_model=ProjectWorkspaceManifest,
    responses=NOT_MODIFIED,
)
async def get_workspace_manifest(
    project_id: UUID,
    request: Request,
    backend: BackendDep,
    gate: DbGateDep,
    locale: LocaleDep,
) -> Response:
    """Return the project's artifact and action capabilities in one stable read."""

    def _build() -> Response:
        plane = request.app.state.control_plane
        registry = request.app.state.phase_registry
        blocker = blocking_phase_key(request, project_id)
        manifest = build_workspace_manifest(
            backend=backend,
            control_plane=plane,
            registry=registry,
            project_id=ProjectId(project_id),
            project_backend_factory=(
                None
                if blocker is not None
                else lambda: open_project_backend_or_404(request, project_id)
            ),
            map_backend=lambda: map_backend_or_none(request, project_id),
            artifact_root=resolve_paths(request, ProjectId(project_id)).artifact_root,
        )
        manifest.indicator_reads_paused = blocker == "indicator_computation"
        payload = manifest.model_dump(mode="json")
        layers = payload["prepared_layers"]
        layers["items"] = localized_layer_names(layers["items"], locale)
        return etagged_json(
            payload, request, cache_control=PRIVATE_REVALIDATE, language=locale
        )

    return await gate.run(_build, label="workspace:manifest")


__all__ = ["router"]
