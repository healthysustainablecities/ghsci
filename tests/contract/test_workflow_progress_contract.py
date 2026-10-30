"""Tier 3 — the executor's progress port over the workflow model.

The cutover's hinge. If this adapter is right, ~40 modules of dispatch, failure
cascade, cancellation and lineage keep working unchanged while their writes land
in ``phase_runs`` and ``task_runs`` instead of ``runs`` and ``tasks``.

So what is checked here is not the adapter's internals but the two things that
would make it silently wrong: that it satisfies the protocol the executor is
typed against, and that a full run's worth of progress calls leaves the workflow
model in the state the workflow engine will read back.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.ids import TaskId
from ghsci.storage.interfaces.backend import OrchestrationProgressBackend
from ghsci.storage.interfaces.task import TaskWrite
from ghsci.storage.interfaces.workflow import PhaseRunRow, WorkflowRunRow
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.progress import WorkflowProgressBackend

pytestmark = pytest.mark.contract

NOW = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
DATA = "data_preparation"


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    instance = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def project(plane: SqliteControlPlane) -> str:
    pid = str(uuid4())
    plane.project_config.save_draft(
        pid, name="LP", codename="lp", config={}, create_if_absent=True
    )
    return pid


@pytest.fixture
def phase(plane: SqliteControlPlane, project: str) -> PhaseRunRow:
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=project,
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase=DATA,
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="running",
            config_snapshot_id=None,
            workflow_definition_json={},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="tester",
            code_version="v1",
            trace_context=None,
            created_at=NOW,
        )
    )
    row = PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow.id,
        phase_key=DATA,
        phase_version=1,
        position=100,
        status="ready",
        created_at=NOW,
    )
    plane.workflow.create_phases([row])
    return row


@pytest.fixture
def backend(
    plane: SqliteControlPlane, phase: PhaseRunRow, project: str
) -> WorkflowProgressBackend:
    return WorkflowProgressBackend(
        workflows=plane.workflow,
        phase=phase,
        project_id=project,
        config_snapshot_id=None,
        code_version="v1",
    )


def _task(
    run_id: Any,
    key: str,
    *,
    depends_on: list[TaskId] | None = None,
    required: bool = True,
) -> TaskWrite:
    return TaskWrite(
        id=TaskId(uuid4()),
        run_id=run_id,
        kind="loader_step",
        node_ref=key,
        depends_on_task_ids=depends_on or [],
        required=required,
    )


def test_it_satisfies_the_port_the_executor_is_typed_against(
    backend: WorkflowProgressBackend,
) -> None:
    """The whole premise. If this fails the executor cannot be handed it, and
    the alternative is rewriting every module that writes progress."""
    typed: OrchestrationProgressBackend = backend

    assert typed.run is not None
    assert typed.task is not None


def test_marking_the_run_running_starts_the_phase(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    backend.run.mark_run_running(phase.id, started_at=NOW)

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "running"


def test_planned_tasks_land_as_task_runs_with_their_edges(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    """The edges are the point: recovery reads these instead of asking the
    registry what depends on what today."""
    region = _task(phase.id, "region")
    grid = _task(phase.id, "grid", depends_on=[region.id])
    backend.task.bulk_insert_tasks([region, grid])

    stored = {t.task_key for t in plane.workflow.list_tasks(phase.id)}
    assert stored == {"region", "grid"}
    assert plane.workflow.list_dependencies(phase.id) == [
        (str(grid.id), str(region.id))
    ]


def test_a_task_id_is_the_task_run_id(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    """No second id space, so nothing has to be correlated afterwards."""
    region = _task(phase.id, "region")
    backend.task.bulk_insert_tasks([region])

    assert [t.id for t in plane.workflow.list_tasks(phase.id)] == [str(region.id)]


def test_a_full_progress_sequence_reaches_a_succeeded_phase(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    """What the executor actually does, in order.

    The end state is what the workflow engine reads back to decide whether to
    advance, so this is the handover in miniature.
    """
    region = _task(phase.id, "region")
    backend.task.bulk_insert_tasks([region])
    backend.run.mark_run_running(phase.id, started_at=NOW)
    backend.task.transition_ready([region.id])
    backend.task.mark_task_running(region.id, started_at=NOW)
    backend.task.complete_task(region.id, status="succeeded", completed_at=NOW)
    backend.run.complete_run(phase.id, status="succeeded", completed_at=NOW)

    stored_phase = plane.workflow.get_phase(phase.id)
    assert stored_phase is not None
    assert stored_phase.status == "succeeded"
    assert [t.status for t in plane.workflow.list_tasks(phase.id)] == ["succeeded"]


def test_partial_success_becomes_a_succeeded_phase_with_warnings(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    """ADR D6: the phase vocabulary has no partial_success.

    Collapsing it here is what keeps that promise while the executor still
    produces the value — an optional indicator failure must not block the
    phase. The warning count comes from the durable task rows, and it names
    the tasks so the UI can say *what* degraded, not just that something did.
    """
    region = _task(phase.id, "region")
    walk = _task(phase.id, "walkability", required=False)
    bike = _task(phase.id, "bikeability", required=False)
    backend.task.bulk_insert_tasks([region, walk, bike])
    backend.run.mark_run_running(phase.id, started_at=NOW)
    for write in (region, walk, bike):
        backend.task.transition_ready([write.id])
        backend.task.mark_task_running(write.id, started_at=NOW)
    backend.task.complete_task(region.id, status="succeeded", completed_at=NOW)
    backend.task.complete_task(walk.id, status="succeeded", completed_at=NOW)
    backend.task.complete_task(bike.id, status="failed", completed_at=NOW, error="boom")
    backend.run.complete_run(phase.id, status="partial_success", completed_at=NOW)

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "succeeded"
    assert stored.warning_count == 1
    assert stored.warning_summary_json == {
        "optional_tasks_not_succeeded": ["bikeability"]
    }


def test_a_failed_required_task_is_not_a_warning(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    """The warning summary counts optional casualties only; a failed required
    task is the phase's failure, not a footnote on its success."""
    region = _task(phase.id, "region")
    backend.task.bulk_insert_tasks([region])
    backend.run.mark_run_running(phase.id, started_at=NOW)
    backend.task.transition_ready([region.id])
    backend.task.mark_task_running(region.id, started_at=NOW)
    backend.task.complete_task(
        region.id, status="failed", completed_at=NOW, error="boom"
    )
    backend.run.complete_run(
        phase.id, status="failed", completed_at=NOW, error="region failed"
    )

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.warning_count == 0
    assert stored.warning_summary_json is None


def test_a_failed_run_fails_the_phase(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    backend.run.mark_run_running(phase.id, started_at=NOW)
    backend.run.complete_run(
        phase.id, status="failed", completed_at=NOW, error="loader exploded"
    )

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error == "loader exploded"


def test_the_canonical_output_reference_is_carried_through(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    """The cross-database link. Without it a published output cannot be traced
    back to the task that produced it."""
    from ghsci.storage.ids import IngestionRunId

    region = _task(phase.id, "region")
    backend.task.bulk_insert_tasks([region])
    backend.task.transition_ready([region.id])
    backend.task.mark_task_running(region.id, started_at=NOW)
    ingestion = IngestionRunId(uuid4())

    backend.task.complete_task(
        region.id,
        status="succeeded",
        completed_at=NOW,
        ingestion_run_id=ingestion,
    )

    stored = plane.workflow.list_tasks(phase.id)[0]
    assert stored.canonical_output_reference == str(ingestion)


@pytest.mark.parametrize(
    ("kind", "field"),
    [
        ("loader_step", "ingestion_run_id"),
        ("indicator_compute", "indicator_result_set_id"),
        ("materialize", "report_run_id"),
    ],
)
@pytest.mark.parametrize("has_output", [False, True])
def test_completed_output_references_survive_adapter_reads_and_reopening(
    backend: WorkflowProgressBackend,
    plane: SqliteControlPlane,
    phase: PhaseRunRow,
    project: str,
    kind: str,
    field: str,
    has_output: bool,
) -> None:
    task = _task(phase.id, "output-roundtrip").model_copy(update={"kind": kind})
    backend.task.bulk_insert_tasks([task])
    backend.task.transition_ready([task.id])
    backend.task.mark_task_running(task.id, started_at=NOW)
    reference = uuid4() if has_output else None
    completed = backend.task.complete_task(
        task.id,
        status="succeeded",
        completed_at=NOW,
        **{field: reference},
    )
    stored = plane.workflow.get_task(str(task.id))
    assert stored is not None
    assert stored.canonical_output_reference == (str(reference) if reference else None)
    rows = [completed, backend.task.get(task.id)]
    # A new connection and adapter simulate the reader after process restart:
    # references must come from durable state, not the completion call's args.
    reopened = SqliteControlPlane(plane.path)
    try:
        resumed = WorkflowProgressBackend(
            workflows=reopened.workflow,
            phase=phase,
            project_id=project,
            config_snapshot_id=None,
            code_version="v1",
        )
        rows.append(resumed.task.get(task.id))
    finally:
        reopened.close()
    for row in rows:
        assert row.status == "succeeded"
        assert row.attempt == 1
        for output_field in (
            "ingestion_run_id",
            "indicator_result_set_id",
            "report_run_id",
        ):
            assert getattr(row, output_field) == (
                reference if output_field == field else None
            )


def test_reads_project_a_phase_in_the_shape_the_executor_expects(
    backend: WorkflowProgressBackend, phase: PhaseRunRow
) -> None:
    """`kind` is the phase key, which only works because the run kinds were
    renamed to the phase names before any of this."""
    row = backend.run.get(phase.id)

    assert str(row.id) == phase.id
    assert row.kind == DATA


def test_the_workflow_advances_after_the_phase_is_durable(
    plane: SqliteControlPlane, phase: PhaseRunRow, project: str
) -> None:
    """Where advancement belongs.

    The phase becoming terminal IS the event, and this adapter is the only
    thing that knows a completing run means a completing phase. Putting the
    hook in finalize_run would mean teaching it about workflows.
    """
    advanced: list[str] = []
    backend = WorkflowProgressBackend(
        workflows=plane.workflow,
        phase=phase,
        project_id=project,
        config_snapshot_id=None,
        code_version="v1",
        on_phase_terminal=advanced.append,
    )

    backend.run.mark_run_running(phase.id, started_at=NOW)
    assert advanced == [], "not while it is still running"

    backend.run.complete_run(phase.id, status="succeeded", completed_at=NOW)
    assert advanced == [phase.id]

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "succeeded", "terminal BEFORE the hook fired"


def test_a_failing_advance_does_not_break_finalization(
    plane: SqliteControlPlane, phase: PhaseRunRow, project: str
) -> None:
    """The phase is terminal either way.

    A failed advance is recoverable — reconciliation resumes non-terminal
    workflows — whereas raising would corrupt the executor's finalization path,
    which is best-effort by design.
    """

    def explode(_phase_id: str) -> None:
        raise RuntimeError("engine unavailable")

    backend = WorkflowProgressBackend(
        workflows=plane.workflow,
        phase=phase,
        project_id=project,
        config_snapshot_id=None,
        code_version="v1",
        on_phase_terminal=explode,
    )
    backend.run.mark_run_running(phase.id, started_at=NOW)

    backend.run.complete_run(phase.id, status="succeeded", completed_at=NOW)

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "succeeded"


def test_a_subprocess_phase_does_not_advance_when_it_reports_terminal(
    plane: SqliteControlPlane, phase: PhaseRunRow, project: str
) -> None:
    """The lock window, found on the first chain that got far enough to try it.

    A worker reports RunComplete and then takes its time exiting, and until it
    has exited it still holds the project database's exclusive writer lock.
    Everything advancement does next wants that database — publication writes
    the marker into it, and the in-process indicator phase opens it — so
    advancing on the report rather than on the exit fails with DbLockedError.

    The phase still goes terminal here. Only the signal waits.
    """
    advanced: list[str] = []
    backend = WorkflowProgressBackend(
        workflows=plane.workflow,
        phase=phase,
        project_id=project,
        config_snapshot_id=None,
        code_version="v1",
        on_phase_terminal=advanced.append,
        advance_on_terminal=False,
    )

    backend.run.mark_run_running(phase.id, started_at=NOW)
    backend.run.complete_run(phase.id, status="succeeded", completed_at=NOW)

    assert advanced == [], "the process still holds the project database"
    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "succeeded", "durable regardless"

    backend.advance_now()
    assert advanced == [phase.id]


def test_a_deferred_advance_that_raises_does_not_escape(
    plane: SqliteControlPlane, phase: PhaseRunRow, project: str
) -> None:
    """advance_now runs on the supervisor's reaper thread, where an escaping
    exception would take out worker teardown rather than one workflow."""

    def explode(_phase_id: str) -> None:
        raise RuntimeError("engine unavailable")

    backend = WorkflowProgressBackend(
        workflows=plane.workflow,
        phase=phase,
        project_id=project,
        config_snapshot_id=None,
        code_version="v1",
        on_phase_terminal=explode,
        advance_on_terminal=False,
    )

    backend.advance_now()


def test_an_empty_replan_cannot_bury_a_durable_dag(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    """The repository's plan-immutability guard cannot see an empty replan
    (no rows, no phase id to look up), so the adapter refuses it here — a
    phase must not report succeeded with its original tasks still pending."""
    backend.task.bulk_insert_tasks([_task(phase.id, "region")])

    with pytest.raises(ValueError, match="empty but durable tasks exist"):
        backend.task.bulk_insert_tasks([])


def test_an_empty_plan_on_a_fresh_phase_is_a_no_op(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    backend.task.bulk_insert_tasks([])

    assert plane.workflow.list_tasks(phase.id) == []


def test_a_task_that_never_ran_can_still_be_settled(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    """The cascade path. When a loader fails, the orchestrator marks every
    dependent ``skipped`` — and those dependents were never claimed, so they
    have no attempt.

    Completion is fenced on the current attempt, which is right for a task that
    ran: a delayed reply from a superseded attempt must not overwrite the one
    that replaced it. A task with no attempt at all has nothing to fence
    against, and fencing it anyway dropped the write silently while still
    handing the caller back a row, so the orchestrator believed it had settled.
    """
    never_ran = _task(phase.id, "downstream_of_a_failure")
    backend.task.bulk_insert_tasks([never_ran])

    backend.task.complete_task(
        never_ran.id,
        status="skipped",
        completed_at=NOW,
        error="upstream task failed",
    )

    stored = plane.workflow.get_task(str(never_ran.id))
    assert stored is not None
    assert stored.status == "skipped", "the cascade write was dropped"
    assert stored.error == "upstream task failed"


def test_settling_an_unstarted_task_cannot_touch_one_that_ran(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    """The unfenced path must not become a way around the fence. It is bounded
    to tasks that have never been claimed, so a running task still settles only
    through its own attempt."""
    ran = _task(phase.id, "claimed")
    backend.task.bulk_insert_tasks([ran])
    backend.task.transition_ready([ran.id])
    backend.task.mark_task_running(ran.id, started_at=NOW)

    assert (
        plane.workflow.settle_unstarted_task(
            str(ran.id), status="skipped", now=NOW, error="should not apply"
        )
        is False
    )

    stored = plane.workflow.get_task(str(ran.id))
    assert stored is not None
    assert stored.status == "running", "a claimed task was settled behind its attempt"


def test_the_tasks_of_a_run_are_listable_for_the_crash_path(
    backend: WorkflowProgressBackend, plane: SqliteControlPlane, phase: PhaseRunRow
) -> None:
    """When a worker dies without reporting, the supervisor enumerates the
    run's tasks to fail whatever was still in flight. Without this method that
    enumeration raised ``AttributeError``, was swallowed, and every task of a
    crashed phase stayed non-terminal."""
    tasks = [_task(phase.id, "one"), _task(phase.id, "two")]
    backend.task.bulk_insert_tasks(tasks)

    listed = backend.task.list_for_run(phase.id)

    assert {row.node_ref for row in listed} == {"one", "two"}
    assert all(row.status == "pending" for row in listed)
