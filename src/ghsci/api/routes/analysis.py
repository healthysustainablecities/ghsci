"""Analysis state (read-model) + the reconcile action.

``analysis`` is the *namespace* for a project's analytical outputs — it is NOT a
run kind. A run is only ever ``apply`` (ingest) or ``indicator_only`` (compute).

- ``GET  /analysis/state`` exposes the freshness oracle (``AnalysisStateService``):
  the observed-vs-desired state of map layers, indicators and results.
- ``POST /analysis/run`` is a thin **reconciler**: it launches the single next
  run needed to converge the project toward ``current`` — an ``apply`` when the
  map layers aren't current, otherwise an ``indicator_only`` compute. It owns the
  one domain rule "indicators require a *fresh* ingest"; the client just tracks
  the returned run and re-invokes after a successful completion until ``current``.
  Each launch delegates to the canonical ``/apply`` and ``/indicators/run``
  handlers, reusing their single-flight + idempotency machinery verbatim.
"""

from __future__ import annotations

import json
import logging
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.analysis_state import AnalysisState, AnalysisStateService
from ghsci.api.dependencies import ProjectConfigRepoDep
from ghsci.api.routes.indicators import run_indicators
from ghsci.api.routes.projects import apply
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
    # The kind of run launched (``apply`` | ``indicator_only``), or ``None`` when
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
def get_analysis_state(project_id: UUID, request: Request) -> AnalysisState:
    return AnalysisStateService(request.app.state.backend).get_state(
        ProjectId(project_id)
    )


@router.post(
    "/{project_id}/analysis/run",
    status_code=status.HTTP_202_ACCEPTED,
    responses={202: {"model": AnalysisRunResponse}},
)
async def run_analysis(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> Response:
    """Reconcile the project toward ``current`` by launching the next run.

    Map layers stale/missing → ``apply`` (worker, build page). Otherwise, only
    indicators stale → ``indicator_only`` (in-process, map stays live). Already
    current or config incomplete → launch nothing.
    """
    backend = request.app.state.backend
    pid = ProjectId(project_id)
    repo.get_project(pid)  # → 404 not_found if absent

    state = AnalysisStateService(backend).get_state(pid)

    # Nothing to launch: already current, or blocked on incomplete config.
    if state.overall_status in _NO_LAUNCH_STATUS:
        return _analysis_response(
            project_id=project_id, status_text=state.overall_status, state=state
        )

    # A run is already advancing the project — return it so the client tracks the
    # same run (level-triggered: convergence is driven by re-reading state).
    if state.active_run_id is not None:
        run = backend.run.get(RunId(UUID(state.active_run_id)))
        return _analysis_response(
            project_id=project_id,
            run_id=run.id,
            run_kind=run.kind,
            status_text=run.status,
            state=state,
            headers={"Location": f"/api/v1/runs/{run.id}"},
        )

    # Launch the single next canonical run, reusing the standalone handlers.
    if state.map_layers.status != "current":
        delegated = await apply(project_id, repo, request)
        run_kind = "apply"
    else:
        delegated = await run_indicators(project_id, repo, request)
        run_kind = "indicator_only"

    run_id = _run_id_from(delegated)
    fresh = AnalysisStateService(backend).get_state(pid)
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
    """Pull ``run_id`` out of a delegated ``apply``/``run_indicators`` 202 body."""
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
