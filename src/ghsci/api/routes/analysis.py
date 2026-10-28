"""Canonical project analysis read model.

``analysis`` is the *namespace* for a project's analytical outputs — it is NOT a
run kind. Execution is owned by a durable workflow whose ordered phases are
``data_preparation`` and ``indicator_computation``.

- ``GET  /analysis/state`` exposes the freshness oracle (``AnalysisStateService``):
  the observed-vs-desired state of map layers, indicators and results.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status

from ghsci.api.analysis_state import AnalysisState
from ghsci.api.dependencies import AnalysisStateDep, DbGateDep
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["analysis"])


@router.get(
    "/{project_id}/analysis/state",
    status_code=status.HTTP_200_OK,
    response_model=AnalysisState,
)
async def get_analysis_state(
    project_id: UUID, state: AnalysisStateDep, gate: DbGateDep
) -> AnalysisState:
    return await gate.run(
        lambda: state.get_state(ProjectId(project_id)), label="analysis:state"
    )


__all__ = ["router"]
