"""Analysis state (read-model) + the reconcile action.

``analysis`` is the *namespace* for a project's analytical outputs — it is NOT a
run kind. A run is either ``data_preparation`` (ingest and transform) or
``indicator_computation`` (compute).

- ``GET  /analysis/state`` exposes the freshness oracle (``AnalysisStateService``):
  the observed-vs-desired state of map layers, indicators and results.
- ``POST /analysis/run`` is a thin **reconciler**: it launches the single next
  run needed to converge the project toward ``current`` — ``data_preparation`` when
  map layers aren't current, otherwise ``indicator_computation``. It owns the
  one domain rule "indicators require a *fresh* ingest"; the client just tracks
  the returned run and re-invokes after a successful completion until ``current``.
  Each launch delegates to the canonical ``/data-preparation/run`` and
  ``/indicators/run``
  handlers, reusing their single-flight + idempotency machinery verbatim.
"""

from __future__ import annotations

import json
import logging
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.analysis_state import AnalysisState, AnalysisStateService
from ghsci.api.dependencies import BackendDep, DbGateDep, ProjectConfigRepoDep
from ghsci.api.routes.indicators import run_indicators
from ghsci.api.routes.projects import run_data_preparation
from ghsci.storage.ids import ProjectId, RunId

router = APIRouter(prefix="/api/v1/projects", tags=["analysis"])

_log = logging.getLogger(__name__)

# Statuses for which the reconciler launches nothing: the project is already
# current, or it's blocked on something only the user can resolve (a config not
# yet complete). ``failed`` is deliberately NOT here — an explicit reconcile call
# retries a failed step; the *client* stops its auto-loop on a failed completion.
_NO_LAUNCH_STATUS = {"current", "incomplete"}


class AnalysisRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    run_id: UUID | None = None
    # The launched kind (``data_preparation`` | ``indicator_computation``), or ``None`` when
    # nothing was launched (already current / blocked). The client tracks the run
    # under this kind so Explore renders the right phase (build page vs map).
    run_kind: str | None = None
    status: str
    state: AnalysisState


@router.get(
    "/{project_id}/analysis/state",
    status_code=status.HTTP_200_OK,
    response_model=AnalysisState,
)
async def get_analysis_state(
    project_id: UUID, backend: BackendDep, gate: DbGateDep
) -> AnalysisState:
    return await gate.run(
        lambda: AnalysisStateService(backend).get_state(ProjectId(project_id)),
        label="analysis:state",
    )


@router.post(
    "/{project_id}/analysis/run",
    status_code=status.HTTP_202_ACCEPTED,
    responses={202: {"model": AnalysisRunResponse}},
)
async def run_analysis(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    backend: BackendDep,
    request: Request,
) -> Response:
    """Reconcile the project toward ``current`` by launching the next run.

    Map layers stale/missing → ``data_preparation`` (worker, build page). Otherwise, only
    indicators stale → ``indicator_computation`` (in-process, map stays live). Already
    current or config incomplete → launch nothing.
    """
    pid = ProjectId(project_id)
    gate = request.app.state.db_gate

    def _load_state() -> AnalysisState:
        repo.get_project(pid)  # → 404 not_found if absent
        return AnalysisStateService(backend).get_state(pid)

    state = await gate.run(_load_state, label="analysis:load")

    # Nothing to launch: already current, or blocked on incomplete config.
    if state.overall_status in _NO_LAUNCH_STATUS:
        return _analysis_response(
            project_id=project_id, status_text=state.overall_status, state=state
        )

    # A run is already advancing the project — return it so the client tracks the
    # same run (level-triggered: convergence is driven by re-reading state).
    active_run_id = state.active_run_id
    if active_run_id is not None:
        run = await gate.run(
            lambda: backend.run.get(RunId(UUID(active_run_id))),
            label="analysis:active-run",
        )
        return _analysis_response(
            project_id=project_id,
            run_id=run.id,
            run_kind=run.kind,
            status_text=run.status,
            state=state,
            headers={"Location": f"/api/v1/runs/{run.id}"},
        )

    # Launch the single next canonical run, reusing the standalone handlers (which gate
    # their own DB work). The awaits stay on the loop.
    if state.map_layers.status != "current":
        delegated = await run_data_preparation(project_id, repo, request)
        run_kind = "data_preparation"
    else:
        delegated = await run_indicators(project_id, repo, request)
        run_kind = "indicator_computation"

    run_id = _run_id_from(delegated)
    fresh = await gate.run(
        lambda: AnalysisStateService(backend).get_state(pid), label="analysis:refresh"
    )
    location = delegated.headers.get("location")
    return _analysis_response(
        project_id=project_id,
        run_id=run_id,
        run_kind=run_kind,
        status_text=fresh.overall_status,
        state=fresh,
        headers={"Location": location} if location else None,
    )


def _run_id_from(response: Response) -> UUID | None:
    """Pull ``run_id`` out of a delegated preparation/indicator 202 body."""
    try:
        body = json.loads(bytes(response.body))
    except (ValueError, TypeError):
        return None
    raw = body.get("run_id")
    return UUID(raw) if isinstance(raw, str) else None


def _analysis_response(
    *,
    project_id: UUID,
    status_text: str,
    state: AnalysisState,
    run_id: UUID | None = None,
    run_kind: str | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    payload = AnalysisRunResponse(
        project_id=project_id,
        run_id=run_id,
        run_kind=run_kind,
        status=status_text,
        state=state,
    )
    return Response(
        content=payload.model_dump_json(),
        status_code=status.HTTP_202_ACCEPTED,
        headers=headers or {},
        media_type="application/json",
    )


__all__ = ["router"]
