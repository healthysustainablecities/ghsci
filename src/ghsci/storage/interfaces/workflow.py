"""Workflow control-plane ports (ADR 0003 §9).

Four execution levels plus output state, deliberately kept apart:

    WorkflowRun -> PhaseRun -> TaskRun -> TaskAttempt
    PhaseOutput / ProjectPhaseState

A phase run that succeeded stays succeeded forever. Whether its output is still
*current* is a different question, answered by ``ProjectPhaseState``, and
answering it must never rewrite history.

Every method that transfers ownership returns a **bool or an id, not None** —
ADR D7 decides who executes by whether a conditional UPDATE matched, so callers
branch on the return value rather than re-reading the row they tried to claim.
Anything that reads-then-writes without that guard is a race in a process that
runs a worker-reader thread, a dispatch thread and request threads at once.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, NamedTuple, Protocol

from pydantic import BaseModel, ConfigDict, Field

from ghsci.domain import RecomputePolicy, SourceUpdateMode
from ghsci.performance import TaskPerformanceMetrics

WorkflowStatus = Literal[
    "pending", "running", "succeeded", "failed", "cancelling", "cancelled"
]
WorkflowScope = Literal["required", "phase_only", "through_descendants"]

# No 'partial_success' and no 'reused' (ADR D6): optional-task failures are
# warnings on a succeeded phase, and reuse is succeeded with reused_output_id
# set. A closed terminal set means no consumer handles a fourth success-ish value.
PhaseStatus = Literal[
    "pending",
    "blocked",
    "ready",
    "running",
    "cancelling",
    "succeeded",
    "failed",
    "cancelled",
    "skipped",
    "unavailable",
]
PublicationStatus = Literal[
    "not_required", "pending", "marker_committed", "published", "failed"
]
TaskStatus = Literal[
    "pending",
    "blocked",
    "ready",
    "running",
    "waiting_retry",
    "succeeded",
    "failed",
    "skipped",
    "cancelling",
    "cancelled",
]
AttemptStatus = Literal[
    "starting",
    "running",
    "succeeded",
    "failed",
    "interrupted",
    "timed_out",
    "cancelled",
]

TERMINAL_WORKFLOW_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "failed", "cancelled"}
)
TERMINAL_PHASE_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "failed", "cancelled", "skipped", "unavailable"}
)
TERMINAL_TASK_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "failed", "skipped", "cancelled"}
)
#: A phase in one of these is in flight: it holds its workflow (nothing after it
#: is chosen until it settles), and it is what a cancel must reach.
IN_FLIGHT_PHASE_STATUSES: frozenset[str] = frozenset({"ready", "running", "cancelling"})

# Derived, never stored: ``ProjectPhaseState`` records what was published and
# what invalidated it, and freshness is computed from that plus the desired
# fingerprint. Storing it would create a second thing to keep in sync.
Freshness = Literal["unavailable", "missing", "current", "stale", "blocked"]


class WorkflowRunRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    project_id: str
    scenario_id: str | None
    scenario_key: str
    scope: WorkflowScope
    start_phase: str | None
    target_phase: str
    recompute_policy: RecomputePolicy = "if_changed"
    """Whether current phase outputs may be reused or must be regenerated."""
    source_update_mode: SourceUpdateMode = "use_available"
    """External acquisition policy, independent from phase recomputation."""
    source_preflight_completed: bool = False
    """The request already resolved the current remote source identity."""
    stop_after_phase: bool
    status: WorkflowStatus
    config_snapshot_id: str | None
    # The COMPLETE definition, not only its hash: a hash proves a registry has
    # not drifted, but cannot tell a resumed workflow which phases it planned.
    workflow_definition_json: dict[str, Any]
    workflow_definition_hash: str
    idempotency_key: str | None
    request_fingerprint: str | None
    created_by: str
    code_version: str
    trace_context: str | None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None


class PhaseRunRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    workflow_run_id: str
    phase_key: str
    phase_version: int
    position: int
    status: PhaseStatus
    desired_input_fingerprint: str | None = None
    actual_input_fingerprint: str | None = None
    generation: int | None = None
    reused_output_id: str | None = None
    publication_status: PublicationStatus = "not_required"
    publication_attempts: int = 0
    relaunch_attempts: int = 0
    artifact_manifest_json: dict[str, Any] | None = None
    warning_count: int = 0
    warning_summary_json: dict[str, Any] | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None
    created_at: datetime


class TaskDownload(BaseModel):
    """How much of a source download has arrived. ``bytes_total`` is None when
    the server did not say how big the file is."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bytes_done: int
    bytes_total: int | None = None


class TaskRunRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    phase_run_id: str
    task_key: str
    task_kind: str
    node_ref: str
    # The phase-completion contract (ADR D6): a phase succeeds when every
    # required task succeeded and the output validator passed.
    required: bool
    status: TaskStatus
    retry_policy_json: dict[str, Any] | None = None
    current_attempt_number: int = 0
    next_attempt_at: datetime | None = None
    canonical_output_reference: str | None = None
    performance_json: TaskPerformanceMetrics | None = None
    # The latest byte count of the download this task waits on, if any.
    download: TaskDownload | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None
    created_at: datetime


class TaskAttemptRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    task_run_id: str
    attempt_number: int = Field(ge=1)
    # A completion event is applied only when this matches the task's current
    # attempt: the worker reader thread can deliver one for a superseded attempt.
    execution_token: str
    process_boot_id: str
    worker_pid: int | None = None
    status: AttemptStatus
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None
    diagnostics_log_uri: str | None = None


class PhaseOutputRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    project_id: str
    scenario_id: str | None
    scenario_key: str
    phase_key: str
    phase_version: int
    generation: int = Field(ge=1)
    phase_run_id: str
    input_fingerprint: str
    semantic_fingerprint: str | None = None
    upstream_output_ids_json: list[str] = Field(default_factory=list)
    artifact_manifest_json: dict[str, Any] | None = None
    validation_result_json: dict[str, Any] | None = None
    created_at: datetime


class ProjectPhaseStateRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: str
    scenario_key: str
    phase_key: str
    current_output_id: str
    generation: int
    input_fingerprint: str
    stale_since: datetime | None = None
    invalidated_by_output_id: str | None = None
    invalidation_reason: str | None = None
    updated_at: datetime


class DuplicateIdempotencyKeyError(RuntimeError):
    """Same key, different request. Maps to HTTP 409."""

    code = "idempotency_key_conflict"


class ActiveWorkflowExistsError(RuntimeError):
    """A workflow is already in flight for this project and scenario.

    Structural: the partial unique index rejects the insert, so this cannot be
    lost to a read-before-write race.
    """

    code = "active_workflow_exists"


class ActorActivity(BaseModel):
    """What one actor has started, aggregated over the whole control plane.

    ``created_by`` is the auth user id, or the literal ``"api"`` when auth is
    disabled (§6.2) — that key belongs to no account and callers drop it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    created_by: str
    workflow_runs: int
    last_run_at: datetime | None = None


class CreatedWorkflow(NamedTuple):
    """A workflow and its phase plan, as stored."""

    workflow: WorkflowRunRow
    phases: list[PhaseRunRow]
    created: bool
    """``False`` for an idempotent replay: both were already there."""


class WorkflowRepository(Protocol):
    """Workflow, phase, task and attempt lifecycle on the control plane."""

    # --- Workflow ---------------------------------------------------

    def create_workflow(self, row: WorkflowRunRow) -> WorkflowRunRow:
        """Insert one workflow.

        Raises ``ActiveWorkflowExistsError`` when one is already in flight for
        the project and scenario, and ``DuplicateIdempotencyKeyError`` when the
        key was used for a different request. An identical repeat returns the
        existing workflow rather than raising — that is what makes a retried
        POST safe across a restart.
        """
        ...

    def create_workflow_with_phases(
        self, row: WorkflowRunRow, phases: list[PhaseRunRow]
    ) -> CreatedWorkflow:
        """Persist a workflow and its complete phase plan atomically.

        An idempotent replay returns the already-stored workflow and its stored
        phases.  A workflow row without its plan is never observable: recovery
        would otherwise mistake an empty, partially-created workflow for one
        that had completed successfully.
        """
        ...

    def get_workflow(self, workflow_run_id: str) -> WorkflowRunRow | None: ...

    def find_active_workflow(
        self, project_id: str, scenario_key: str
    ) -> WorkflowRunRow | None: ...

    def list_non_terminal_workflows(self) -> list[WorkflowRunRow]:
        """Every workflow startup reconciliation has to resume."""
        ...

    def get_latest_workflow(
        self, project_id: str, scenario_key: str
    ) -> WorkflowRunRow | None: ...

    def list_workflows(
        self, project_id: str, scenario_key: str, *, limit: int
    ) -> list[WorkflowRunRow]:
        """A project's workflows, newest first: the run history."""
        ...

    def list_actor_activity(self) -> list[ActorActivity]:
        """Runs started and last start time, per actor, for the whole plane.

        One ``GROUP BY`` rather than a query per row of the administration
        console's user table.

        Counts runs whose PROJECT still exists: ``workflow_runs`` cascades from
        ``projects``, so deleting a project takes its run history with it. This
        is activity on live projects, not a lifetime total, and the console
        labels the column that way.
        """
        ...

    def last_completed_at_by_project(self, scenario_key: str) -> dict[str, datetime]:
        """When each project's most recent finished workflow ended (succeeded,
        failed or cancelled), keyed by project id: the project list's "last run".

        One ``GROUP BY`` for the whole plane. A project that never finished a
        workflow has no entry.
        """
        ...

    def set_workflow_status(
        self,
        workflow_run_id: str,
        *,
        status: WorkflowStatus,
        expected: WorkflowStatus | None = None,
        error: str | None = None,
        completed_at: datetime | None = None,
        started_at: datetime | None = None,
    ) -> bool:
        """Compare-and-set the workflow status; ``True`` when it matched."""
        ...

    def request_cancel(self, workflow_run_id: str) -> bool:
        """Move an unfinished workflow to ``cancelling``; ``False`` once it ended.

        Idempotent. No phase becomes ``ready`` after it (:meth:`set_phase_ready`).
        """
        ...

    # --- Advancement claim (ADR D8) ---------------------------------

    def claim_advance(
        self, workflow_run_id: str, *, token: str, boot_id: str, now: datetime
    ) -> bool:
        """Take the advancement claim; ``True`` when this caller won it.

        Task-level compare-and-set does not prevent two completion signals from
        each selecting and launching the same next phase. Only this does.
        """
        ...

    def release_advance(self, workflow_run_id: str, *, token: str) -> bool: ...

    def clear_stale_advance_claims(self, *, current_boot_id: str) -> int:
        """Release claims held by a dead process. Startup only."""
        ...

    # --- Phases -----------------------------------------------------

    def create_phases(self, rows: list[PhaseRunRow]) -> None: ...

    def list_phases(self, workflow_run_id: str) -> list[PhaseRunRow]:
        """Ordered by ``position``."""
        ...

    def get_phase(self, phase_run_id: str) -> PhaseRunRow | None: ...

    def set_phase_ready(self, phase_run_id: str) -> bool:
        """Promote a planned phase to ``ready``; ``True`` when it matched.

        Compare-and-set from pending/blocked, so two advancers cannot both
        promote — and hence launch — the same phase. Refused as well once the
        workflow is ``cancelling`` or has ended.
        """
        ...

    def reset_phase_for_resume(self, phase_run_id: str) -> bool:
        """Return an executor abandoned by an earlier boot to ``ready``."""
        ...

    def claim_phase_start(
        self, phase_run_id: str, *, now: datetime, fingerprint: str | None
    ) -> bool:
        """Move a ``ready`` phase to ``running`` and stamp its fingerprint.

        Stamped here and never recomputed: the defect this replaces re-derived a
        historical fingerprint with whatever code happened to be reading it.
        """
        ...

    def complete_phase(
        self,
        phase_run_id: str,
        *,
        status: PhaseStatus,
        now: datetime,
        error: str | None = None,
        warning_count: int = 0,
        warning_summary_json: dict[str, Any] | None = None,
    ) -> bool:
        """Settle a phase that is not yet terminal; False when it already is.

        A verdict that ends the phase short (``failed``, ``cancelled``,
        ``unavailable``) settles its unfinished tasks in the same transaction: one
        that had begun is ``failed``, one that had not is ``skipped``, and under
        ``cancelled`` both are ``cancelled``; their open attempts are closed. So a
        phase is not left stopped over a task that reads as running or waiting,
        whichever path stopped it.
        """
        ...

    def set_publication_status(
        self,
        phase_run_id: str,
        *,
        status: PublicationStatus,
        expected: PublicationStatus | None = None,
    ) -> bool: ...

    def list_unresolved_publications(self) -> list[PhaseRunRow]:
        """Phases whose publication a crash left mid-flight."""
        ...

    def count_task_stats(self, workflow_run_id: str) -> dict[str, tuple[int, int]]:
        """``{phase_run_id: (total, succeeded)}`` in one query.

        The always-on status poll needs exactly two integers per phase;
        serializing every task row for them was the polling loop's biggest
        repeated cost.
        """
        ...

    def increment_publication_attempts(self, phase_run_id: str) -> int:
        """Bump and return the durable publication retry count.

        Durable because the retry loop is the 2s reconciler: an in-memory
        count would reset on every restart and the bound would never bind.
        """
        ...

    def increment_relaunch_attempts(self, phase_run_id: str) -> int:
        """Bump and return the durable executor-relaunch count."""
        ...

    # --- Tasks ------------------------------------------------------

    def create_tasks(
        self, rows: list[TaskRunRow], edges: list[tuple[str, str]]
    ) -> None:
        """Persist a phase's task DAG. ``edges`` are ``(task, depends_on)``.

        One unit: a task set without its edges would schedule everything at once.
        An exact replay is a no-op; a different graph for an existing phase is
        rejected so recovery cannot merge planner versions.
        """
        ...

    def list_tasks(self, phase_run_id: str) -> list[TaskRunRow]: ...

    def get_task(self, task_run_id: str) -> TaskRunRow | None:
        """One task row by id, or ``None``.

        The progress adapter reads a single task after every transition, three
        times per task. Doing that through :meth:`list_tasks` made a phase cost
        O(tasks²) rows for no reason other than the absence of this method.
        """
        ...

    def list_dependencies(self, phase_run_id: str) -> list[tuple[str, str]]: ...

    def promote_ready_tasks(self, phase_run_id: str) -> list[str]:
        """Move tasks whose dependencies all succeeded to ``ready``.

        The frontier is computed from the persisted edges, never from the
        current registry — that is what makes resume safe.
        """
        ...

    def promote_due_retries(self, *, now: datetime) -> list[str]:
        """Move ``waiting_retry`` tasks whose backoff has elapsed to ``ready``.

        Separate from :meth:`promote_ready_tasks`: a retrying task's
        dependencies already succeeded, and what gates it is the clock.
        """
        ...

    def claim_task(
        self,
        task_run_id: str,
        *,
        attempt_id: str,
        token: str,
        boot_id: str,
        now: datetime,
    ) -> int | None:
        """Claim a ``ready`` task and open its attempt in one transaction.

        Returns the attempt number, or ``None`` when another caller won.
        """
        ...

    def complete_task(
        self,
        task_run_id: str,
        *,
        status: TaskStatus,
        token: str,
        now: datetime,
        canonical_output_reference: str | None = None,
        error: str | None = None,
        next_attempt_at: datetime | None = None,
        performance_json: TaskPerformanceMetrics | None = None,
    ) -> bool:
        """Record a terminal task outcome, if ``token`` is the current attempt.

        A stale token is rejected rather than applied: a delayed completion from
        a superseded attempt must not overwrite current state.
        """
        ...

    def record_task_download(
        self, task_run_id: str, *, bytes_done: int, bytes_total: int | None
    ) -> None:
        """Overwrite the byte count of the download ``task_run_id`` waits on.

        Display only: no state machine reads it, so it is not fenced by an
        attempt token, and a task that downloads nothing never gets a row.
        """
        ...

    def settle_unstarted_task(
        self, task_run_id: str, *, status: TaskStatus, now: datetime, error: str | None
    ) -> bool:
        """Drive a task that was NEVER claimed to a terminal status.

        The cascade path needs this. When a loader fails, every dependent is
        marked ``skipped`` — and none of them were ever claimed, so none has an
        attempt for :meth:`complete_task` to fence on.

        Bounded to ``current_attempt_number = 0`` so it cannot become a way
        around that fence: anything that has ever run still settles only
        through its own attempt. Returns whether a row moved.
        """
        ...

    def get_current_attempt(self, task_run_id: str) -> TaskAttemptRow | None: ...

    def interrupt_attempts_from_earlier_boots(
        self, *, current_boot_id: str, now: datetime
    ) -> list[str]:
        """Mark attempts owned by a dead process ``interrupted``.

        Returns their task ids. Replaces the blanket orphan sweep, which failed
        every non-terminal row regardless of who owned it.
        """
        ...

    def resolve_interrupted_task(
        self, task_run_id: str, *, requeue: bool, now: datetime, error: str | None
    ) -> bool:
        """Settle a task whose attempt was interrupted by a dead process.

        ``requeue`` sends it back to ``ready`` for a fresh attempt; otherwise it
        fails. Token-free on purpose: the attempt that owned the token belonged
        to a process that no longer exists, so requiring one would make the very
        tasks recovery exists for unrecoverable.
        """
        ...


class PhaseOutputRepository(Protocol):
    """Publication, current-output pointers and invalidation."""

    def publish(
        self,
        output: PhaseOutputRow,
        *,
        invalidates: list[str],
        now: datetime,
    ) -> PhaseOutputRow:
        """Publish an output and invalidate descendants, in one transaction.

        ``invalidates`` are descendant phase keys, supplied by the registry —
        the repository does not know the phase graph. Idempotent on
        ``phase_run_id``: a reconciler retrying after a crash between the
        project marker and this commit returns the existing output.
        """
        ...

    def next_generation(
        self, project_id: str, scenario_key: str, phase_key: str
    ) -> int: ...

    def get_current(
        self, project_id: str, scenario_key: str, phase_key: str
    ) -> ProjectPhaseStateRow | None: ...

    def list_current(
        self, project_id: str, scenario_key: str
    ) -> list[ProjectPhaseStateRow]: ...

    def list_all_current(self) -> list[ProjectPhaseStateRow]:
        """Every current-output pointer, of every project and scenario."""
        ...

    def restamp_input_fingerprint(
        self,
        project_id: str,
        scenario_key: str,
        phase_key: str,
        *,
        stored: str,
        replacement: str,
    ) -> bool:
        """Re-encode a current publication's input fingerprint: the pointer's and
        its output's, only while both still hold ``stored`` (a publication in
        between keeps its own). For a change of how the digest is computed, never
        of what it was computed over. Returns whether it rewrote."""
        ...

    def invalidate_current(
        self,
        project_id: str,
        scenario_key: str,
        phase_key: str,
        *,
        now: datetime,
        reason: str = "data_removed",
        workflow_run_id: str | None = None,
    ) -> bool:
        """Stop serving a current output while retaining its generation.

        ``workflow_run_id`` is supplied only for a reversible, same-input
        upstream refresh. Permanent invalidations (changed inputs, removed
        data, or a newly published upstream generation) omit it.
        """
        ...

    def restore_workflow_invalidations(
        self, workflow_run_id: str, *, now: datetime
    ) -> int:
        """Restore only reversible invalidations owned by ``workflow_run_id``.

        Returns the number of serving pointers restored. Rows converted to a
        permanent publication/input invalidation are deliberately untouched.
        """
        ...

    def get_output(self, output_id: str) -> PhaseOutputRow | None: ...


__all__ = [
    "IN_FLIGHT_PHASE_STATUSES",
    "TERMINAL_PHASE_STATUSES",
    "TERMINAL_TASK_STATUSES",
    "TERMINAL_WORKFLOW_STATUSES",
    "ActiveWorkflowExistsError",
    "AttemptStatus",
    "CreatedWorkflow",
    "DuplicateIdempotencyKeyError",
    "Freshness",
    "PhaseOutputRepository",
    "PhaseOutputRow",
    "PhaseRunRow",
    "PhaseStatus",
    "ProjectPhaseStateRow",
    "PublicationStatus",
    "TaskAttemptRow",
    "TaskDownload",
    "TaskRunRow",
    "TaskStatus",
    "WorkflowRepository",
    "WorkflowRunRow",
    "WorkflowScope",
    "WorkflowStatus",
]
