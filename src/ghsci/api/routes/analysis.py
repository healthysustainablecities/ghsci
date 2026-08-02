"""Canonical project analysis read model.

``analysis`` is the *namespace* for a project's analytical outputs — it is NOT a
run kind. Execution is owned by a durable workflow whose ordered phases are
``data_preparation`` and ``indicator_computation``.

- ``GET  /analysis/state`` exposes the freshness oracle (``AnalysisStateService``):
  the observed-vs-desired state of map layers, indicators and results.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Request, status

from ghsci.api.analysis_state import AnalysisState, AnalysisStateService
from ghsci.api.dependencies import BackendDep, DbGateDep
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["analysis"])


@router.get(
    "/{project_id}/analysis/state",
    status_code=status.HTTP_200_OK,
    response_model=AnalysisState,
)
async def get_analysis_state(
    project_id: UUID, request: Request, backend: BackendDep, gate: DbGateDep
) -> AnalysisState:
    return await gate.run(
        lambda: _analysis_state_service(request, backend).get_state(
            ProjectId(project_id)
        ),
        label="analysis:state",
    )


def _analysis_state_service(
    request: Request, backend: BackendDep
) -> AnalysisStateService:
    plane = getattr(request.app.state, "control_plane", None)
    registry = getattr(request.app.state, "phase_registry", None)
    return AnalysisStateService(
        backend,
        workflow_outputs=plane.phase_output if plane is not None else None,
        workflow_repository=plane.workflow if plane is not None else None,
        phase_registry=registry,
    )


__all__ = ["router"]
