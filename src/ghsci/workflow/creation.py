"""Workflow creation.

Turning a request into a plan (ADR 0003 §12). Everything a workflow will ever
do is decided here and then frozen: which phases, in what order, against which
configuration snapshot, under which registry definition. Nothing downstream
re-decides any of it, which is what makes a workflow resumable by a process
that was not running when it was created.

Creation is the only place that may refuse. Once a workflow exists the engine
never says no — it advances, or it records why it stopped — so validation that
belongs to the request has to happen before the row is written.

The phase rows are created in the same call, not lazily when each phase is
reached. A plan that materialises as it goes is a plan nobody can show you: the
dashboard's timeline, and the answer to "what is this going to do", both need
the whole shape up front.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from ghsci.domain import RecomputePolicy, SourceUpdateMode
from ghsci.storage.ids import new_row_id
from ghsci.storage.interfaces.workflow import (
    Freshness,
    PhaseRunRow,
    WorkflowRepository,
    WorkflowRunRow,
    WorkflowScope,
)
from ghsci.workflow.registry import PhaseRegistry
from ghsci.workflow.scope import assert_prerequisites_current, select_phases


class NothingToDoError(Exception):
    """The request selected no phases.

    Not an error condition so much as an answer: everything the request asked
    for is already current. Raised rather than returning an empty workflow
    because a workflow row that never runs anything would appear in history as
    a thing that happened.
    """

    code = "workflow_nothing_to_do"


@dataclass(frozen=True)
class WorkflowRequest:
    """What the caller asked for, before any of it is validated."""

    project_id: str
    scope: WorkflowScope
    target_phase: str
    start_phase: str | None = None
    recompute_policy: RecomputePolicy = "if_changed"
    source_update_mode: SourceUpdateMode = "use_available"
    source_preflight_completed: bool = False
    stop_after_phase: bool = False
    scenario_id: str | None = None
    config_snapshot_id: str | None = None
    idempotency_key: str | None = None
    request_fingerprint: str | None = None
    created_by: str = "api"
    trace_context: str | None = None


def create_workflow(
    request: WorkflowRequest,
    *,
    workflows: WorkflowRepository,
    registry: PhaseRegistry,
    freshness: dict[str, Freshness],
    code_version: str,
    fingerprints: dict[str, str | None] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[WorkflowRunRow, list[PhaseRunRow]]:
    """Plan and persist one workflow.

    Raises :class:`NothingToDoError` when the request selects no phases,
    ``PrerequisiteStaleError`` when an explicitly requested phase cannot run,
    ``ActiveWorkflowExistsError`` when one is already in flight, and
    ``DuplicateIdempotencyKeyError`` when the key was used for a different
    request. An identical repeat returns the existing workflow and its phases.
    """

    # Only an *explicit* start is prerequisite-checked. A `required` run has no
    # start phase to defend: it computes one, and by construction that one is
    # the earliest phase that needs work — so its prerequisites are current or
    # it would have started earlier.
    if request.start_phase is not None:
        assert_prerequisites_current(registry, request.start_phase, freshness)

    selected = select_phases(
        registry,
        scope=request.scope,
        target_phase=request.target_phase,
        freshness=freshness,
        start_phase=request.start_phase,
        recompute_policy=request.recompute_policy,
    )
    if not selected:
        raise NothingToDoError(
            f"nothing to run for project {request.project_id}: every selected "
            "phase is already current"
        )

    created_at = now()
    workflow = WorkflowRunRow(
        id=str(new_row_id()),
        project_id=request.project_id,
        scenario_id=request.scenario_id,
        # Non-null discriminator, because SQLite treats NULLs as distinct and
        # the one-active-workflow index hangs off this column (ADR D15).
        scenario_key=request.scenario_id or "",
        scope=request.scope,
        start_phase=request.start_phase,
        target_phase=request.target_phase,
        recompute_policy=request.recompute_policy,
        source_update_mode=request.source_update_mode,
        source_preflight_completed=request.source_preflight_completed,
        stop_after_phase=request.stop_after_phase,
        status="pending",
        config_snapshot_id=request.config_snapshot_id,
        # The whole definition, not just its hash: a resumed workflow has to
        # know which phases it planned, and a hash can only tell it whether the
        # registry has drifted since.
        workflow_definition_json=registry.definition_document(),
        workflow_definition_hash=registry.definition_hash(),
        idempotency_key=request.idempotency_key,
        request_fingerprint=request.request_fingerprint,
        created_by=request.created_by,
        code_version=code_version,
        trace_context=request.trace_context,
        created_at=created_at,
    )

    phases = [
        PhaseRunRow(
            id=str(new_row_id()),
            workflow_run_id=workflow.id,
            phase_key=key,
            phase_version=registry.get(key).version,
            # Sparse, so a phase can be inserted between two others later
            # without renumbering a plan that is supposed to be immutable.
            position=(index + 1) * 100,
            # The first is startable now; the rest wait on what precedes them.
            # The engine promotes each in turn, so this only has to be the
            # honest starting state, not a running commentary.
            status="pending" if index == 0 else "blocked",
            # Stamped at creation, from the same derivation the freshness
            # comparison just used. It has to be the plan's own value rather
            # than one computed when the phase finishes: a phase that publishes
            # a fingerprint taken at completion records what the config had
            # become by then, and the next run compares against an input this
            # one never actually ran on.
            desired_input_fingerprint=(fingerprints or {}).get(key),
            created_at=created_at,
        )
        for index, key in enumerate(selected)
    ]
    # One transaction. A crash can leave neither record or the complete plan,
    # never an active workflow with no phases that recovery would incorrectly
    # mark succeeded. An identical idempotent retry returns the stored plan.
    return workflows.create_workflow_with_phases(workflow, phases)


__all__ = ["NothingToDoError", "WorkflowRequest", "create_workflow"]
