"""Workflow API.

``POST /projects/{project_id}/workflow-runs`` — the one command that replaces
browser-owned chaining. The client says what it wants; the server decides which
phases that means, persists the plan, and drives it.

The request body is deliberately about *intent* rather than mechanism. There is
no "run data preparation then indicators" — that is the server's job to work
out from scope, target and what is currently fresh. A client that had to name
the sequence would be a client that has to be updated whenever the sequence
changes, which is exactly the coupling being removed.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Header, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from ghsci.api.errors import (
    ActiveWorkflowConflictError,
    IdempotencyKeyConflictError,
    PhasePrerequisiteStaleError,
)
from ghsci.code_version import code_version
from ghsci.settings import ProjectConfig
from ghsci.storage.interfaces.project_config import UnknownProjectError
from ghsci.storage.interfaces.workflow import (
    ActiveWorkflowExistsError,
    DuplicateIdempotencyKeyError,
    WorkflowScope,
)
from ghsci.workflow.creation import NothingToDoError, WorkflowRequest, create_workflow
from ghsci.workflow.freshness import phase_states
from ghsci.workflow.scope import PrerequisiteStaleError, derive_freshness

# Same prefix as every other project-scoped router. Declared here rather
# than at include time because that is where the others declare it, and a
# route that mounted at /projects/... instead of /api/v1/projects/... would
# be reachable but invisible to any client following the convention.
router = APIRouter(prefix="/api/v1/projects", tags=["workflow"])


class CreateWorkflowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: WorkflowScope = "required"
    """``required`` runs whatever is not current through the target.

    The default, because it is the only one a user can choose without already
    knowing the state of their project.
    """

    start_phase: str | None = None
    """Required by ``phase_only`` and ``through_descendants``, ignored by
    ``required`` — which computes its own start."""

    target_phase: str = "indicator_computation"
    """Defaults to indicators rather than reports because report generation is
    registered but unimplemented; naming it explicitly still works and falls
    back to the furthest available phase."""

    force: bool = False
    stop_after_phase: bool = False
    scenario_id: str | None = None


class PhaseSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    phase_key: str
    position: int
    status: str
    # Execution and freshness are separate answers and the UI shows them
    # separately: a phase can be succeeded and stale at the same time.
    freshness: str


class CreateWorkflowResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_run_id: str
    status: str
    scope: str
    target_phase: str
    phases: list[PhaseSummary] = Field(default_factory=list)


@router.post(
    "/{project_id}/workflow-runs",
    response_model=CreateWorkflowResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_workflow_run(
    project_id: str,
    body: CreateWorkflowRequest,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> CreateWorkflowResponse:
    """Plan and start a workflow.

    202, not 201: the workflow is durably planned when this returns, but the
    work it describes has barely begun. A 201 would imply the thing the client
    asked for exists, and what exists is the intention to produce it.
    """

    plane = request.app.state.control_plane
    registry = request.app.state.phase_registry
    engine = request.app.state.workflow_engine
    analysis_state = request.app.state.analysis_state

    # The DRAFT, not a snapshot. Freshness answers "is what was published
    # still what you want", and what the user wants is what they have most
    # recently edited — a snapshot would compare a past run against a past
    # intent and always agree.
    draft = plane.project_config.get_draft(project_id)
    if draft is None:
        raise UnknownProjectError(project_id)
    config = ProjectConfig.model_validate(draft)

    freshness_states = phase_states(
        registry=registry,
        outputs=plane.phase_output,
        project_id=project_id,
        scenario_key=body.scenario_id or "",
        desired=analysis_state.compute_fingerprints(config),
    )
    freshness = derive_freshness(registry, freshness_states)

    try:
        workflow, phases = create_workflow(
            WorkflowRequest(
                project_id=project_id,
                scope=body.scope,
                target_phase=body.target_phase,
                start_phase=body.start_phase,
                force=body.force,
                stop_after_phase=body.stop_after_phase,
                scenario_id=body.scenario_id,
                idempotency_key=idempotency_key,
                request_fingerprint=_fingerprint(body),
                created_by="api",
                trace_context=request.headers.get("traceparent"),
            ),
            workflows=plane.workflow,
            registry=registry,
            freshness=freshness,
            code_version=code_version(),
        )
    except PrerequisiteStaleError as exc:
        # Translated at the boundary: the domain error knows the phase graph,
        # the HTTP error knows RFC 9457. Neither should know both.
        raise PhasePrerequisiteStaleError(
            requested_phase=exc.requested_phase,
            blocking_phase=exc.blocking_phase,
            recommended_start_phase=exc.recommended_start_phase,
        ) from exc
    except ActiveWorkflowExistsError as exc:
        raise ActiveWorkflowConflictError(project_id) from exc
    except DuplicateIdempotencyKeyError as exc:
        raise IdempotencyKeyConflictError(str(exc)) from exc
    except NothingToDoError:
        # 200, not 202 and not an error: the caller asked for a state the
        # project is already in, and got it. Nothing was created, so the body
        # carries no workflow id.
        response.status_code = status.HTTP_200_OK
        return CreateWorkflowResponse(
            workflow_run_id="",
            status="nothing_to_do",
            scope=body.scope,
            target_phase=body.target_phase,
        )

    # After the commit, never inside it. A workflow that failed to start is
    # still a workflow that exists, and reconciliation will pick it up; one that
    # started before it was durable would be a worker with no record.
    engine.advance(workflow.id)

    # Re-read: advance() has promoted the first phase and moved the workflow to
    # running, and the rows captured above are the plan, not the state. Serving
    # them would tell the client its workflow is pending while a phase is
    # already executing — and that is the value a polling client keys off.
    workflow = plane.workflow.get_workflow(workflow.id) or workflow
    phases = plane.workflow.list_phases(workflow.id) or phases

    return CreateWorkflowResponse(
        workflow_run_id=workflow.id,
        status=workflow.status,
        scope=workflow.scope,
        target_phase=workflow.target_phase,
        phases=[
            PhaseSummary(
                id=phase.id,
                phase_key=phase.phase_key,
                position=phase.position,
                status=phase.status,
                freshness=freshness.get(phase.phase_key, "missing"),
            )
            for phase in phases
        ],
    )


def _fingerprint(body: CreateWorkflowRequest) -> str:
    """What "the same request" means for idempotency.

    The body alone: two calls with one key and different scopes are a client
    bug, and returning the first workflow for the second would hide it.
    """

    from ghsci._hashing import canonical_json

    payload: dict[str, Any] = body.model_dump(mode="json")
    return canonical_json(payload)


__all__ = ["router"]
