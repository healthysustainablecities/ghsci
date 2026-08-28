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

import re
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ghsci.api.analysis_state import AnalysisStateService
from ghsci.api.auth_dependencies import request_identity
from ghsci.api.dependencies import (
    BackendDep,
    DbGateDep,
    EventBusDep,
    WorkerSupervisorDep,
)
from ghsci.api.errors import (
    ActiveWorkflowConflictError,
    IdempotencyKeyConflictError,
    InvalidIdempotencyKeyError,
    PhasePrerequisiteStaleError,
    WorkflowRequestInvalidError,
    WorkflowUnavailableError,
)
from ghsci.code_version import code_version
from ghsci.domain import RecomputePolicy, SourceUpdateMode
from ghsci.performance import TaskPerformanceMetrics
from ghsci.settings import ProjectConfig
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId, RunId
from ghsci.storage.interfaces.project_config import UnknownProjectError
from ghsci.storage.interfaces.workflow import (
    TERMINAL_WORKFLOW_STATUSES,
    ActiveWorkflowExistsError,
    DuplicateIdempotencyKeyError,
    Freshness,
    WorkflowScope,
)
from ghsci.workflow.creation import NothingToDoError, WorkflowRequest, create_workflow
from ghsci.workflow.freshness import desired_fingerprints, phase_states
from ghsci.workflow.scope import PrerequisiteStaleError, derive_freshness


# Same prefix as every other project-scoped router. Declared here rather
# than at include time because that is where the others declare it, and a
# route that mounted at /projects/... instead of /api/v1/projects/... would
# be reachable but invisible to any client following the convention.
def _actor(request: Request) -> str:
    """The authenticated user id, or ``"api"`` when auth is disabled (§6.2)."""

    identity = request_identity(request)
    return str(identity.user.id) if identity is not None else "api"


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
    """Defaults to indicators rather than reports because report generation is
    registered but unimplemented; naming it explicitly still works and falls
    back to the furthest available phase."""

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


def _remote_osm_source_changed(
    *, project_id: str, plane: Any, deployment: Any
) -> bool | None:
    """Revalidate the project's pinned OSM identity without mutating its data.

    ``None`` means no durable remote pin exists, so normal data preparation is
    required. The pin is advanced only by a successful loader run.
    """

    pin = plane.cache_catalog.get_project_source(project_id, "osm")
    if pin is None or pin.provider != "osm_extract":
        return None
    source = plane.cache_catalog.get_source(pin.provider, pin.source_key)
    if source is None:
        return None
    aoi_bbox = source.metadata.get("aoi_bbox")
    if not isinstance(aoi_bbox, list) or len(aoi_bbox) != 4:
        return None

    from ghsci.loaders.builtins.osm import OsmLoader

    resolved = OsmLoader.resolve_source_with_context(
        {
            "aoi_bbox": aoi_bbox,
            "osm_extract_source": source.metadata.get("extract_source", "any"),
        },
        cache_catalog_path=plane.path,
        cache_enabled=bool(deployment is not None and deployment.cache.enabled),
        source_update_mode="check_for_updates",
    )
    return bool(resolved.identity_sha256 != pin.identity_sha256)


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
    # What the inspector reports per row. The attempt number is a retry detail
    # that reads as noise at "Attempt 1" — how long the step took is the thing
    # a user watching a half-hour data preparation actually wants.
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None
    performance_json: TaskPerformanceMetrics | None = None


class PhaseSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    phase_key: str
    position: int
    status: str
    tasks_total: int = 0
    tasks_succeeded: int = 0
    warning_count: int = 0
    error: str | None = None
    # The wall clock the bar counts from, and the instant it stops. Sent by the
    # server rather than stamped when the client first sees `running`, so a
    # reload mid-run reports how long the phase has actually been going instead
    # of restarting at zero — and a settled phase can still report its total.
    started_at: datetime | None = None
    completed_at: datetime | None = None
    # Execution and freshness are separate answers and the UI shows them
    # separately: a phase can be succeeded and stale at the same time.
    freshness: str
    tasks: list[TaskSummary] = Field(default_factory=list)


class WorkflowStateResponse(BaseModel):
    """What a client polls while a workflow runs.

    Carries execution and freshness separately for every phase, and task counts
    rather than a single percentage: the phases measure different things (tasks
    for data preparation, indicators for computation), so one bar spanning both
    would be a fiction.
    """

    model_config = ConfigDict(extra="forbid")

    workflow_run_id: str
    status: str
    scope: str
    target_phase: str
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


# UUIDv4 or v7, per the recommendation in
# draft-ietf-httpapi-idempotency-key-header. Deliberately narrower than "any
# UUID": the point of the header is a value a client cannot accidentally
# collide on, and v1/v3/v5 are derived from inputs a caller may well repeat.
_IDEMPOTENCY_KEY_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[47][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def _validate_idempotency_key(value: str | None) -> None:
    """Refuse a key that cannot carry the guarantee the header promises.

    An absent header is fine — idempotency is opt-in. What is refused is a
    present but unusable one, because every way that goes wrong is quiet: an
    empty header is a *key* rather than the absence of one, so a client whose
    templated value came out blank gets its second run silently answered with
    the first workflow.
    """
    if value is None:
        return
    if not _IDEMPOTENCY_KEY_RE.fullmatch(value):
        raise InvalidIdempotencyKeyError(
            "Idempotency-Key must be a UUIDv4 or v7 (per RFC 9562); "
            f"received {value[:64]!r}"
        )


def _control_plane(request: Request) -> Any:
    plane = getattr(request.app.state, "control_plane", None)
    if plane is None:
        raise WorkflowUnavailableError()
    return plane


def _capacity_wait_reason(
    engine: Any, workflow_status: str, phases: list[PhaseSummary]
) -> str | None:
    """Why a queued phase cannot start, for a workflow that has one.

    Guarded twice before asking the engine, because this rides the app's most
    frequent poll and the answer costs a memory probe and a statvfs: a settled
    workflow has nothing waiting, and neither does one whose phases are all
    running or done. A cancelled workflow can still own `pending` rows, which
    is why the status check is not just an optimisation.
    """
    if engine is None or workflow_status in TERMINAL_WORKFLOW_STATUSES:
        return None
    if not any(phase.status in ("pending", "blocked") for phase in phases):
        return None
    reason: str | None = engine.capacity_block_reason()
    return reason


def _workflow_state_response(
    *,
    workflow: Any,
    plane: Any,
    registry: Any,
    backend: Any,
    include_tasks: bool,
    engine: Any = None,
) -> WorkflowStateResponse:
    draft = backend.project_config.get_draft(ProjectId(UUID(workflow.project_id)))
    freshness: dict[str, Freshness] = {}
    if draft is not None:
        try:
            config = ProjectConfig.model_validate(draft)
        except ValidationError:
            # Partial drafts are first-class (PUT /draft accepts them and
            # completeness is validated only at apply). Freshness is simply
            # unanswerable against an incomplete intent — the phases render
            # 'unavailable' — but the workflow's execution state must keep
            # flowing: erroring here blanked the status bar and the Cancel
            # button mid-run the moment a required setting was cleared.
            config = None
        if config is not None:
            desired = AnalysisStateService(backend).compute_fingerprints(config)
            freshness = derive_freshness(
                registry,
                phase_states(
                    registry=registry,
                    outputs=plane.phase_output,
                    project_id=workflow.project_id,
                    scenario_key=workflow.scenario_key,
                    desired=desired,
                ),
            )
    stats = plane.workflow.count_task_stats(workflow.id)
    rows = list(plane.workflow.list_phases(workflow.id))
    # A phase-only run plans rows for its own phases and nothing else, so
    # serving just the run's rows erased every sibling phase from the client
    # timeline — no start time in the bar, no task list in the inspector —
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
        total, succeeded = stats.get(phase.id, (0, 0))
        # The full task rows ride only on the per-run detail endpoint, polled
        # while the inspector is open. The always-on summary poll pays for two
        # integers, not N serialized rows per tick.
        tasks = plane.workflow.list_tasks(phase.id) if include_tasks else []
        phases.append(
            PhaseSummary(
                id=phase.id,
                phase_key=phase.phase_key,
                position=phase.position,
                status=phase.status,
                tasks_total=total,
                tasks_succeeded=succeeded,
                warning_count=phase.warning_count,
                error=phase.error,
                started_at=phase.started_at,
                completed_at=phase.completed_at,
                freshness=freshness.get(phase.phase_key, "unavailable"),
                tasks=[
                    TaskSummary(
                        id=task.id,
                        task_key=task.task_key,
                        task_kind=task.task_kind,
                        node_ref=task.node_ref,
                        required=task.required,
                        status=task.status,
                        current_attempt_number=task.current_attempt_number,
                        started_at=task.started_at,
                        completed_at=task.completed_at,
                        error=task.error,
                        performance_json=task.performance_json,
                    )
                    for task in tasks
                ],
            )
        )
    return WorkflowStateResponse(
        workflow_run_id=workflow.id,
        status=workflow.status,
        scope=workflow.scope,
        target_phase=workflow.target_phase,
        error=workflow.error,
        waiting_reason=_capacity_wait_reason(engine, workflow.status, phases),
        phases=phases,
    )


@router.get("/{project_id}/workflow-state", response_model=WorkflowStateResponse | None)
async def get_project_workflow_state(
    project_id: str, request: Request, backend: BackendDep, gate: DbGateDep
) -> WorkflowStateResponse | None:
    """The project's active workflow, or its latest terminal workflow.

    Returning terminal state keeps the phase timeline useful after completion;
    a reload must not erase the user's execution history from the Analysis UI.

    This is the always-on summary poll: task *counts* per phase, no task rows
    — the per-run detail endpoint carries those for the opened inspector.
    """

    def read() -> WorkflowStateResponse | None:
        # Validate both syntax and project existence at the same boundary as
        # the create command; an unknown project is not "no workflow".
        project_pid = ProjectId(UUID(project_id))
        backend.project_config.get_project(project_pid)
        plane = _control_plane(request)
        workflow = plane.workflow.find_active_workflow(
            project_id, ""
        ) or plane.workflow.get_latest_workflow(project_id, "")
        if workflow is None:
            return None
        return _workflow_state_response(
            workflow=workflow,
            plane=plane,
            registry=request.app.state.phase_registry,
            backend=backend,
            engine=getattr(request.app.state, "workflow_engine", None),
            include_tasks=False,
        )

    # Through the admission gate like every sibling read: this is the app's
    # most frequent request, and as a bare sync handler it competed for the
    # shared threadpool the gate exists to protect.
    return await gate.run(read, label="workflow:project-state")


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
    backend: BackendDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> CreateWorkflowResponse:
    """Plan and start a workflow.

    202, not 201: the workflow is durably planned when this returns, but the
    work it describes has barely begun. A 201 would imply the thing the client
    asked for exists, and what exists is the intention to produce it.
    """

    # Before anything is read, mirrored or frozen: a malformed key is the
    # client's mistake, and it should cost nothing to tell them so.
    _validate_idempotency_key(idempotency_key)

    plane = _control_plane(request)
    registry = request.app.state.phase_registry
    engine = request.app.state.workflow_engine
    # Built per request from the injected backend, the way every other route
    # builds it. It was read off app.state here, which nothing sets — an
    # AttributeError that surfaced as a 500 the first time this was called
    # against a real server.
    analysis_state = AnalysisStateService(backend)

    # Registry membership is deployment state and cannot be expressed by the
    # static Pydantic schema. Validate it before freezing a snapshot so a typo
    # produces a structured client error and no harmless-but-noisy orphan.
    try:
        target = registry.get(body.target_phase)
        start = registry.get(body.start_phase) if body.start_phase else None
    except Exception as exc:
        raise WorkflowRequestInvalidError(str(exc)) from exc
    if start is not None and start.display_order > target.display_order:
        raise WorkflowRequestInvalidError("start_phase cannot come after target_phase")

    # The DRAFT, not a snapshot. Freshness answers "is what was published
    # still what you want", and what the user wants is what they have most
    # recently edited — a snapshot would compare a past run against a past
    # intent and always agree.
    project_pid = ProjectId(UUID(project_id))
    draft = backend.project_config.get_draft(project_pid)
    if draft is None:
        raise UnknownProjectError(project_id)
    config = ProjectConfig.model_validate(draft)

    # Mirror the project into the control plane.
    #
    # workflow_runs.project_id is a real foreign key to the control plane's own
    # projects table, and projects still live in the DuckDB global tier — so a
    # workflow for a project the control plane has never heard of fails that
    # constraint. Verified: it does.
    #
    # A bridge, and deliberately one-directional: DuckDB stays the source of
    # truth for project identity until the tier moves, and this only ensures the
    # row the foreign key needs exists. It disappears when projects move, not
    # before — dropping the FK instead would have removed the thing that caught
    # this in the first place.
    identity = backend.project_config.get_project(project_pid)
    plane.project_config.save_draft(
        project_pid,
        name=identity.name,
        codename=identity.codename,
        config=draft,
        # Ensure-exists is the whole point of the bridge: the control plane has
        # never seen this project until its first workflow. DuckDB above is the
        # authority for identity — get_project already 404'd if it wasn't real.
        create_if_absent=True,
    )
    desired = analysis_state.compute_fingerprints(config)
    freshness_states = phase_states(
        registry=registry,
        outputs=plane.phase_output,
        project_id=project_id,
        scenario_key=body.scenario_id or "",
        desired=desired,
    )
    freshness = derive_freshness(registry, freshness_states)
    # Stamped onto the phase rows so publication records the fingerprint the
    # phase was planned against, which is what the next run compares to.
    fingerprints = desired_fingerprints(registry=registry, desired=desired)

    source_changed = False
    if (
        body.source_update_mode == "check_for_updates"
        and freshness.get("data_preparation") == "current"
    ):
        if plane.workflow.find_active_workflow(project_id, body.scenario_id or ""):
            raise ActiveWorkflowConflictError(project_id)
        changed = _remote_osm_source_changed(
            project_id=project_id,
            plane=plane,
            deployment=getattr(request.app.state, "deployment", None),
        )
        if changed is False:
            response.status_code = status.HTTP_200_OK
            return CreateWorkflowResponse(
                workflow_run_id="",
                status="nothing_to_do",
                scope=body.scope,
                target_phase=body.target_phase,
            )
        source_changed = changed is True

    if source_changed:
        # The upstream identity changed even though the previously published
        # output still matches the project settings. Mark data preparation as
        # needing work for this planning decision; publication invalidation is
        # persisted immediately after the workflow row is created below.
        freshness = {**freshness, "data_preparation": "stale"}

    # Freeze only once the request is known to produce a workflow. An unchanged
    # conditional source check is a read/revalidation command, not a new project
    # version. Every actual phase still reads this exact immutable snapshot even
    # if the draft changes while an earlier phase runs.
    # Attribution (§6.2): the authenticated user, not the literal "api". This
    # is what makes `workflow.created_by == project.owner_id` a real invariant
    # and lets the worker derive the owner's upload sandbox from it. Falls back
    # to "api" in `disabled` mode, where there is no identity.
    actor = _actor(request)
    snapshot = backend.project_config.create_snapshot(
        project_pid,
        config,
        source="api",
        code_version=code_version(),
        created_by=actor,
    )
    plane.project_config.mirror_snapshot(snapshot)

    try:
        # Planning and admission-time invalidation are one control-plane
        # transaction. Clients can therefore never observe an accepted rerun
        # while still being allowed to serve results that depend on it.
        with plane.unit_of_work():
            workflow, phases = create_workflow(
                WorkflowRequest(
                    project_id=project_id,
                    scope=body.scope,
                    target_phase=body.target_phase,
                    start_phase=body.start_phase,
                    recompute_policy=body.recompute_policy,
                    source_update_mode=body.source_update_mode,
                    source_preflight_completed=source_changed,
                    stop_after_phase=body.stop_after_phase,
                    scenario_id=body.scenario_id,
                    config_snapshot_id=str(snapshot.id),
                    idempotency_key=idempotency_key,
                    request_fingerprint=_fingerprint(body),
                    created_by=actor,
                    trace_context=request.headers.get("traceparent"),
                ),
                workflows=plane.workflow,
                registry=registry,
                freshness=freshness,
                code_version=code_version(),
                fingerprints=fingerprints,
            )

            first = phases[0]
            serving = plane.phase_output.get_current(
                project_id, body.scenario_id or "", first.phase_key
            )
            same_inputs = (
                serving is not None
                and serving.stale_since is None
                and first.desired_input_fingerprint is not None
                and serving.input_fingerprint == first.desired_input_fingerprint
                and not source_changed
            )
            invalidation_reason = (
                "upstream_refresh_pending"
                if same_inputs
                else (
                    "upstream_source_changed"
                    if source_changed
                    else "upstream_inputs_changed"
                )
            )
            invalidated_at = datetime.now(UTC)
            for phase_key in registry.descendants(first.phase_key):
                plane.phase_output.invalidate_current(
                    project_id,
                    body.scenario_id or "",
                    phase_key,
                    now=invalidated_at,
                    reason=invalidation_reason,
                    workflow_run_id=workflow.id if same_inputs else None,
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


__all__ = ["router", "runs_router"]


@runs_router.get("/{workflow_run_id}", response_model=WorkflowStateResponse)
async def get_workflow_run(
    workflow_run_id: str, request: Request, backend: BackendDep, gate: DbGateDep
) -> WorkflowStateResponse:
    """The durable state of one workflow, with full per-task detail.

    Read from the control plane, not from process memory, so a client that
    reconnects after a restart — or one that was never connected — sees the same
    answer as one that watched the whole thing. Polled only while the task
    inspector is open, which is why the task rows ride here and not on the
    project summary.
    """

    def read() -> WorkflowStateResponse:
        plane = _control_plane(request)
        workflow = plane.workflow.get_workflow(workflow_run_id)
        if workflow is None:
            raise NotFoundError(f"workflow run {workflow_run_id} not found")
        return _workflow_state_response(
            workflow=workflow,
            plane=plane,
            registry=request.app.state.phase_registry,
            backend=backend,
            engine=getattr(request.app.state, "workflow_engine", None),
            include_tasks=True,
        )

    return await gate.run(read, label="workflow:run-state")


@runs_router.post(
    "/{workflow_run_id}/cancel",
    response_model=CancelWorkflowResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def cancel_workflow_run(
    workflow_run_id: str,
    request: Request,
    worker_supervisor: WorkerSupervisorDep,
    event_bus: EventBusDep,
) -> CancelWorkflowResponse:
    """Request cancellation of the workflow's currently executing phase."""

    plane = _control_plane(request)
    workflow = plane.workflow.get_workflow(workflow_run_id)
    if workflow is None:
        raise NotFoundError(f"workflow run {workflow_run_id} not found")
    if workflow.status in TERMINAL_WORKFLOW_STATUSES:
        return CancelWorkflowResponse(
            workflow_run_id=workflow.id, status="already_terminal"
        )
    plane.workflow.set_workflow_status(
        workflow.id, status="cancelling", expected=workflow.status
    )
    for phase in plane.workflow.list_phases(workflow.id):
        if phase.status not in ("ready", "running", "cancelling"):
            continue
        phase_run_id = RunId(UUID(phase.id))
        # Both signals on purpose: the supervisor terminates a subprocess
        # executor, the bus reaches an in-process one.
        worker_supervisor.cancel(phase_run_id)
        event_bus.request_cancel(phase_run_id)
    # Covers cancellation before any phase launched. Active execution observes
    # the signal and calls back after its durable terminal transition.
    request.app.state.workflow_engine.advance(workflow.id)
    return CancelWorkflowResponse(
        workflow_run_id=workflow.id, status="cancellation_requested"
    )
