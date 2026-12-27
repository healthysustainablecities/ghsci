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

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ghsci._hashing import canonical_json
from ghsci.api.analysis_state import compute_fingerprints
from ghsci.api.auth_dependencies import request_owner_id
from ghsci.api.dependencies import (
    DbGateDep,
    EventBusDep,
    WorkerSupervisorDep,
    admission_exempt_endpoint,
    get_backend,
    get_control_plane,
    get_deployment,
    get_maintenance_backend,
)
from ghsci.api.errors import (
    ActiveWorkflowConflictError,
    IdempotencyKeyConflictError,
    PhasePrerequisiteStaleError,
    WorkflowRequestInvalidError,
    WorkflowRunInUseError,
)
from ghsci.api.idempotency import IdempotencyKeyHeader, validate_uuid_idempotency_key
from ghsci.api.openapi import problem_responses
from ghsci.api.workflow_service import (
    cancel_workflow_run as _cancel_workflow_run,
)
from ghsci.api.workflow_service import (
    create_workflow_run as _create_workflow_run,
)
from ghsci.assets.impact import INDICATOR_COMPUTATION
from ghsci.domain import RecomputePolicy, SourceUpdateMode
from ghsci.indicators.metrics import indicator_progress
from ghsci.performance import TaskPerformanceMetrics
from ghsci.settings import ProjectConfig
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.workflow import (
    TERMINAL_WORKFLOW_STATUSES,
    ActiveWorkflowExistsError,
    DuplicateIdempotencyKeyError,
    Freshness,
    TaskDownload,
    WorkflowScope,
)
from ghsci.storage.project_lifecycle import ProjectLifecycle
from ghsci.workflow.creation import NothingToDoError, WorkflowRequest
from ghsci.workflow.freshness import current_freshness
from ghsci.workflow.scope import PrerequisiteStaleError

# Same prefix as every other project-scoped router. Declared here rather
# than at include time because that is where the others declare it, and a
# route that mounted at /projects/... instead of /api/v1/projects/... would
# be reachable but invisible to any client following the convention.
router = APIRouter(prefix="/api/v1/projects", tags=["workflow"])
# Workflow runs are not project-scoped in the URL once they exist — the id
# identifies them — so they get their own router rather than a nested path
# that would repeat a project id the server already knows.
runs_router = APIRouter(prefix="/api/v1/workflow-runs", tags=["workflow"])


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
    """Defaults to indicators: the report is the last step, which a caller
    names (the app does). An unavailable target falls back to the furthest
    available phase."""

    recompute_policy: RecomputePolicy = "if_changed"
    """Reuse current outputs when unchanged, or explicitly regenerate them."""
    source_update_mode: SourceUpdateMode = "use_available"
    """Explicit source acquisition policy, independent of phase selection."""
    stop_after_phase: bool = False
    scenario_id: str | None = None

    @model_validator(mode="after")
    def validate_phase_selection(self) -> CreateWorkflowRequest:
        if self.scenario_id is not None:
            raise ValueError(
                "scenario workflows are not available in this release; omit scenario_id"
            )
        if self.scope in ("phase_only", "through_descendants"):
            if self.start_phase is None:
                raise ValueError(f"{self.scope} requires start_phase")
        if self.scope == "phase_only" and self.start_phase != self.target_phase:
            raise ValueError("phase_only requires target_phase to equal start_phase")
        return self


class TaskSummary(BaseModel):
    """One durable task row for the on-demand workflow detail view."""

    model_config = ConfigDict(extra="forbid")

    id: str
    task_key: str
    task_kind: str
    node_ref: str
    required: bool
    status: str
    current_attempt_number: int = 0
    # What the run panel reports per row. The attempt number is a retry detail
    # that reads as noise at "Attempt 1" — how long the step took is the thing
    # a user watching a half-hour data preparation actually wants.
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None
    performance_json: TaskPerformanceMetrics | None = None
    # How much of the source download this step waits on has arrived, so a
    # 12-minute download reads as progress rather than a frozen clock.
    download: TaskDownload | None = None


class PhaseSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    phase_key: str
    position: int
    status: str
    # What the phase counts for a reader: one data preparation step, one indicator
    # however many outputs it has (`tasks` holds those), one report.
    steps_total: int = 0
    steps_done: int = 0
    warning_count: int = 0
    error: str | None = None
    # The wall clock the bar counts from, and the instant it stops. Sent by the
    # server rather than stamped when the client first sees `running`, so a
    # reload mid-run reports how long the phase has actually been going instead
    # of restarting at zero — and a settled phase can still report its total.
    started_at: datetime | None = None
    completed_at: datetime | None = None
    # False for a phase backfilled from an earlier run: it is history shown
    # beside this run, not work this run will do, so it stays out of progress.
    in_run: bool = True
    # Execution and freshness are separate answers and the UI shows them
    # separately: a phase can be succeeded and stale at the same time.
    freshness: str
    tasks: list[TaskSummary] = Field(default_factory=list)


class WorkflowStateResponse(BaseModel):
    """What a client polls while a workflow runs.

    Carries execution and freshness separately for every phase, and task counts
    rather than a single percentage: the phases count different things (source
    steps for data preparation, indicators for computation), so the client fills
    one cell per phase from its counts and reads the run as the average of the
    cells. The bar and the step tally are then one number.
    """

    model_config = ConfigDict(extra="forbid")

    workflow_run_id: str
    status: str
    scope: str
    target_phase: str
    # What the run was asked to do, which `scope` alone does not say: a run that
    # looks for newer sources and one that runs every step again share a scope.
    start_phase: str | None = None
    recompute_policy: RecomputePolicy = "if_changed"
    source_update_mode: SourceUpdateMode = "use_available"
    error: str | None = None
    # Set only while a phase is queued and the host cannot take it: an apply
    # worker's full budget does not fit, or the concurrency ceiling is reached.
    # Without it a deferred phase and a phase nobody has started look identical
    # to the client — both are just `pending` — and the run reads as hung.
    waiting_reason: str | None = None
    phases: list[PhaseSummary] = Field(default_factory=list)


class CreateWorkflowResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_run_id: str
    status: str
    scope: str
    target_phase: str
    phases: list[PhaseSummary] = Field(default_factory=list)


class CancelWorkflowResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_run_id: str
    status: Literal["cancellation_requested", "already_terminal"]


def _project_freshness(
    *,
    plane: Any,
    registry: Any,
    project_id: str,
    scenario_key: str,
    lifecycle: ProjectLifecycle | None,
) -> dict[str, Freshness]:
    """Each phase's freshness against the project's current draft."""
    draft = plane.project_config.get_draft(ProjectId(UUID(project_id)))
    if draft is None:
        return {}
    try:
        config = ProjectConfig.model_validate(draft)
    except ValidationError:
        # Partial drafts are first-class (PUT /draft accepts them and
        # completeness is validated only at apply). Freshness is simply
        # unanswerable against an incomplete intent — the phases render
        # 'unavailable' — but the workflow's execution state must keep
        # flowing: erroring here blanked the status bar and the Cancel
        # button mid-run the moment a required setting was cleared.
        return {}
    return current_freshness(
        registry=registry,
        outputs=plane.phase_output,
        project_id=project_id,
        scenario_key=scenario_key,
        desired=compute_fingerprints(config),
        lifecycle=lifecycle,
    )


def _workflow_state_response(
    *,
    workflow: Any,
    plane: Any,
    registry: Any,
    include_tasks: bool,
    lifecycle: ProjectLifecycle | None,
    engine: Any = None,
    freshness: dict[str, Freshness] | None = None,
) -> WorkflowStateResponse:
    # A caller serving many runs of one project computes it once and passes it.
    if freshness is None:
        freshness = _project_freshness(
            plane=plane,
            registry=registry,
            project_id=str(workflow.project_id),
            scenario_key=workflow.scenario_key,
            lifecycle=lifecycle,
        )
    stats = plane.workflow.count_task_stats(workflow.id)
    rows = list(plane.workflow.list_phases(workflow.id))
    # A phase-only run plans rows for its own phases and nothing else, so
    # serving just the run's rows erased every sibling phase from the client
    # timeline — no start time in the bar, no task list in the run panel —
    # even though the run that last executed the phase is durably recorded.
    # Backfill each absent registry phase from the run that produced its
    # current output. No output (never ran, or reset away) stays absent, and
    # the client keeps its freshness-only placeholder for that phase.
    present = {row.phase_key for row in rows}
    for phase_key in registry.keys():
        if phase_key in present:
            continue
        state = plane.phase_output.get_current(
            str(workflow.project_id), workflow.scenario_key, phase_key
        )
        output = (
            plane.phase_output.get_output(state.current_output_id) if state else None
        )
        row = plane.workflow.get_phase(str(output.phase_run_id)) if output else None
        if row is None:
            continue
        rows.append(row)
        # The backfilled phase's task counts live under its own workflow run.
        stats.update(plane.workflow.count_task_stats(row.workflow_run_id))
    # Registry order, not row position: positions are run-relative (always
    # 100, 200, … within a run), so rows drawn from different runs collide.
    order = {key: index for index, key in enumerate(registry.keys())}
    rows.sort(key=lambda row: order.get(row.phase_key, len(order)))
    phases: list[PhaseSummary] = []
    for phase in rows:
        steps_total, steps_done = stats.get(phase.id, (0, 0))
        # The full task rows ride only on the per-run detail endpoint, polled
        # while the run panel is open. The always-on summary poll pays for two
        # integers, not N serialized rows per tick: the indicator phase reads its
        # rows to count them, and sends the integers.
        tasks = plane.workflow.list_tasks(phase.id) if include_tasks else []
        if phase.phase_key == INDICATOR_COMPUTATION:
            steps_total, steps_done = indicator_progress(
                {
                    task.node_ref: task.status
                    for task in tasks or plane.workflow.list_tasks(phase.id)
                }
            )
        phases.append(
            PhaseSummary(
                id=phase.id,
                phase_key=phase.phase_key,
                position=phase.position,
                status=phase.status,
                steps_total=steps_total,
                steps_done=steps_done,
                warning_count=phase.warning_count,
                error=phase.error,
                started_at=phase.started_at,
                completed_at=phase.completed_at,
                in_run=phase.workflow_run_id == workflow.id,
                freshness=freshness.get(phase.phase_key, "unavailable"),
                tasks=[
                    TaskSummary.model_validate(task, from_attributes=True)
                    for task in tasks
                ],
            )
        )
    return WorkflowStateResponse(
        workflow_run_id=workflow.id,
        status=workflow.status,
        scope=workflow.scope,
        target_phase=workflow.target_phase,
        start_phase=workflow.start_phase,
        recompute_policy=workflow.recompute_policy,
        source_update_mode=workflow.source_update_mode,
        error=workflow.error,
        # Why the next phase cannot start, if capacity is what holds it. The
        # engine decides which phase is next and probes the box (a memory probe
        # and a statvfs) only for that one. A cancelled workflow can still own
        # `pending` rows, which is why the status check comes first.
        waiting_reason=None
        if engine is None or workflow.status in TERMINAL_WORKFLOW_STATUSES
        else engine.capacity_block_reason(rows),
        phases=phases,
    )


@router.get("/{project_id}/workflow-state", response_model=WorkflowStateResponse | None)
async def get_project_workflow_state(
    project_id: str, request: Request, gate: DbGateDep
) -> WorkflowStateResponse | None:
    """The project's active workflow, or its latest terminal workflow.

    Returning terminal state keeps the phase timeline useful after completion;
    a reload must not erase the user's execution history from the Analysis UI.

    This is the always-on summary poll: task *counts* per phase, no task rows
    — the per-run detail endpoint carries those for the open run panel.
    """

    def read() -> WorkflowStateResponse | None:
        # Validate both syntax and project existence at the same boundary as
        # the create command; an unknown project is not "no workflow".
        project_pid = ProjectId(UUID(project_id))
        plane = get_control_plane(request)
        plane.project_config.get_project(project_pid)
        workflow = plane.workflow.find_active_workflow(
            project_id, ""
        ) or plane.workflow.get_latest_workflow(project_id, "")
        if workflow is None:
            return None
        return _workflow_state_response(
            workflow=workflow,
            plane=plane,
            registry=request.app.state.phase_registry,
            engine=getattr(request.app.state, "workflow_engine", None),
            include_tasks=False,
            lifecycle=get_backend(request).project_lifecycle,
        )

    # Through the admission gate like every sibling read: this is the app's
    # most frequent request, and as a bare sync handler it competed for the
    # shared threadpool the gate exists to protect.
    return await gate.run(read, label="workflow:project-state")


class WorkflowRunHistoryItem(WorkflowStateResponse):
    # False for the latest run and for one the current results come from.
    removable: bool


class WorkflowRunListResponse(BaseModel):
    """A project's run history, newest first."""

    model_config = ConfigDict(extra="forbid")

    items: list[WorkflowRunHistoryItem]


@router.get("/{project_id}/workflow-runs", response_model=WorkflowRunListResponse)
async def list_project_workflow_runs(
    project_id: str,
    request: Request,
    gate: DbGateDep,
    limit: int = Query(20, ge=1, le=100),
) -> WorkflowRunListResponse:
    """The project's workflows, newest first, each as its summary poll shows it.

    Task counts per phase, no task rows: a client opens one run's rows through
    ``GET /workflow-runs/{id}``, the same as for the current run.
    """

    def read() -> WorkflowRunListResponse:
        project_pid = ProjectId(UUID(project_id))
        plane = get_control_plane(request)
        plane.project_config.get_project(project_pid)
        registry = request.app.state.phase_registry
        engine = getattr(request.app.state, "workflow_engine", None)
        lifecycle = get_backend(request).project_lifecycle
        # Every row is the same project and scenario: one draft validation and
        # one freshness pass for the page, not one per run.
        freshness = _project_freshness(
            plane=plane,
            registry=registry,
            project_id=project_id,
            scenario_key="",
            lifecycle=lifecycle,
        )
        removable = plane.workflow.list_removable(project_id, "")
        return WorkflowRunListResponse(
            items=[
                WorkflowRunHistoryItem(
                    **dict(
                        _workflow_state_response(
                            workflow=workflow,
                            plane=plane,
                            registry=registry,
                            engine=engine,
                            include_tasks=False,
                            lifecycle=lifecycle,
                            freshness=freshness,
                        )
                    ),
                    removable=workflow.id in removable,
                )
                for workflow in plane.workflow.list_workflows(
                    project_id, "", limit=limit
                )
            ]
        )

    return await gate.run(read, label="workflow:run-history")


@router.delete("/{project_id}/workflow-runs", status_code=status.HTTP_204_NO_CONTENT)
async def remove_earlier_workflow_runs(
    project_id: UUID, request: Request, gate: DbGateDep
) -> None:
    """Remove every run from the history that is ``removable``.

    Only the record of the runs goes: results, reports and saved snapshots stay.
    """
    plane = get_control_plane(request)
    await gate.run(
        lambda: plane.workflow.delete_workflows(str(project_id), ""),
        label="workflow:remove-runs",
    )


@router.post(
    "/{project_id}/workflow-runs",
    response_model=CreateWorkflowResponse,
    status_code=status.HTTP_202_ACCEPTED,
    # 409: another workflow is active, or a prerequisite phase is not current.
    # 422: the request is invalid, or its Idempotency-Key named another request.
    responses={
        # 200: every phase through the target is current, so nothing was planned.
        200: {
            "model": CreateWorkflowResponse,
            "description": "Nothing to do: status is nothing_to_do and "
            "workflow_run_id is empty",
        },
        **problem_responses(409, 422),
    },
)
def create_workflow_run(
    project_id: str,
    body: CreateWorkflowRequest,
    request: Request,
    response: Response,
    idempotency_key: IdempotencyKeyHeader = None,
) -> CreateWorkflowResponse:
    """Plan and start a workflow.

    202, not 201: the workflow is durably planned when this returns, but the
    work it describes has barely begun. A 201 would imply the thing the client
    asked for exists, and what exists is the intention to produce it.
    """

    # Before anything is read or frozen: a malformed key is the
    # client's mistake, and it should cost nothing to tell them so.
    validate_uuid_idempotency_key(idempotency_key)

    plane = get_control_plane(request)
    registry = request.app.state.phase_registry
    engine = request.app.state.workflow_engine

    # Registry membership is deployment state and cannot be expressed by the
    # static Pydantic schema — request-shape validation, so it stays in the
    # route and produces a structured client error before anything is frozen.
    try:
        target = registry.get(body.target_phase)
        start = registry.get(body.start_phase) if body.start_phase else None
    except Exception as exc:
        raise WorkflowRequestInvalidError(str(exc)) from exc
    if start is not None and start.display_order > target.display_order:
        raise WorkflowRequestInvalidError("start_phase cannot come after target_phase")

    # The sequence itself — draft read, control-plane bridge, freshness,
    # source revalidation, snapshot freeze, plan + invalidation transaction,
    # engine advance — lives in the service beside its siblings
    # (deletion_service, transfer_service, template_instantiation). The route
    # keeps parsing, attribution and the domain→RFC 9457 translations below.
    command = WorkflowRequest(
        project_id=project_id,
        scope=body.scope,
        target_phase=body.target_phase,
        start_phase=body.start_phase,
        recompute_policy=body.recompute_policy,
        source_update_mode=body.source_update_mode,
        stop_after_phase=body.stop_after_phase,
        scenario_id=body.scenario_id,
        idempotency_key=idempotency_key,
        # What "the same request" means for idempotency: the body alone. Two
        # calls with one key and different scopes are a client bug, and
        # returning the first workflow for the second would hide it.
        request_fingerprint=canonical_json(body.model_dump(mode="json")),
        # Attribution (§6.2): the authenticated user, not the literal "api".
        # This is what makes workflow.created_by == project.owner_id a real
        # invariant and lets the worker derive the owner's upload sandbox from
        # it. Falls back to "api" in disabled mode, where there is no identity.
        created_by=request_owner_id(request) or "api",
        trace_context=request.headers.get("traceparent"),
    )
    try:
        outcome = _create_workflow_run(
            command,
            anchor=get_maintenance_backend(request).project_anchor,
            plane=plane,
            registry=registry,
            engine=engine,
            deployment=get_deployment(request),
            lifecycle=get_backend(request).project_lifecycle,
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

    return CreateWorkflowResponse(
        workflow_run_id=outcome.workflow.id,
        status=outcome.workflow.status,
        scope=outcome.workflow.scope,
        target_phase=outcome.workflow.target_phase,
        phases=[
            PhaseSummary(
                id=phase.id,
                phase_key=phase.phase_key,
                position=phase.position,
                status=phase.status,
                freshness=outcome.freshness.get(phase.phase_key, "missing"),
            )
            for phase in outcome.phases
        ],
    )


__all__ = ["router", "runs_router"]


@runs_router.get("/{workflow_run_id}", response_model=WorkflowStateResponse)
async def get_workflow_run(
    workflow_run_id: UUID, request: Request, gate: DbGateDep
) -> WorkflowStateResponse:
    """The durable state of one workflow, with full per-task detail.

    Read from the control plane, not from process memory, so a client that
    reconnects after a restart — or one that was never connected — sees the same
    answer as one that watched the whole thing. Polled only while the task
    run panel is open, which is why the task rows ride here and not on the
    project summary.
    """

    def read() -> WorkflowStateResponse:
        plane = get_control_plane(request)
        workflow = plane.workflow.get_workflow(str(workflow_run_id))
        if workflow is None:
            raise NotFoundError(f"workflow run {workflow_run_id} not found")
        return _workflow_state_response(
            workflow=workflow,
            plane=plane,
            registry=request.app.state.phase_registry,
            engine=getattr(request.app.state, "workflow_engine", None),
            include_tasks=True,
            lifecycle=get_backend(request).project_lifecycle,
        )

    return await gate.run(read, label="workflow:run-state")


@runs_router.delete(
    "/{workflow_run_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(409),
)
async def remove_workflow_run(
    workflow_run_id: UUID, request: Request, gate: DbGateDep
) -> None:
    """Remove one run from its project's history, with its steps and errors.

    409 ``workflow_run_in_use`` for the latest run and for one the current results
    come from.
    """

    def remove() -> None:
        plane = get_control_plane(request)
        workflow = plane.workflow.get_workflow(str(workflow_run_id))
        if workflow is None:
            raise NotFoundError(f"workflow run {workflow_run_id} not found")
        if not plane.workflow.delete_workflows(
            str(workflow.project_id), workflow.scenario_key, only=workflow.id
        ):
            raise WorkflowRunInUseError(workflow.id)

    await gate.run(remove, label="workflow:remove-run")


@runs_router.post(
    "/{workflow_run_id}/cancel",
    response_model=CancelWorkflowResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@admission_exempt_endpoint
def cancel_workflow_run(
    workflow_run_id: UUID,
    request: Request,
    worker_supervisor: WorkerSupervisorDep,
    event_bus: EventBusDep,
) -> CancelWorkflowResponse:
    """Request cancellation of the workflow's currently executing phase."""

    plane = get_control_plane(request)
    workflow = plane.workflow.get_workflow(str(workflow_run_id))
    if workflow is None:
        raise NotFoundError(f"workflow run {workflow_run_id} not found")
    requested = _cancel_workflow_run(
        workflow.id,
        plane=plane,
        engine=request.app.state.workflow_engine,
        supervisor=worker_supervisor,
        event_bus=event_bus,
    )
    return CancelWorkflowResponse(
        workflow_run_id=workflow.id,
        status="cancellation_requested" if requested else "already_terminal",
    )
