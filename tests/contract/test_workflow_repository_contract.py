"""Tier 3 — the workflow repositories.

The schema invariants are pinned separately, at SQL level. What is pinned here
is the behaviour built on top of them, and specifically the four things the
engine's correctness rests on (ADR 0003 D7, D8, D12, D14):

* a claim transfers ownership to exactly one caller;
* a stale attempt cannot complete a task that has moved on;
* publication is idempotent and invalidates descendants;
* a failed rerun leaves the previous output current.

These are the properties that a duplicate scheduler signal, a delayed IPC
message, or a crash between the project marker and the control-plane commit
would otherwise break.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.performance import TaskPerformanceMetrics
from ghsci.storage.interfaces.workflow import (
    ActiveWorkflowExistsError,
    DuplicateIdempotencyKeyError,
    PhaseOutputRow,
    PhaseRunRow,
    TaskRunRow,
    WorkflowRunRow,
)
from ghsci.storage.sqlite.backend import SqliteControlPlane

pytestmark = pytest.mark.contract

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)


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
        pid,
        name="Las Palmas",
        codename="las-palmas",
        config={},
        create_if_absent=True,
    )
    return pid


def _workflow(
    plane: SqliteControlPlane,
    project_id: str,
    *,
    status: str = "running",
    idempotency_key: str | None = None,
    request_fingerprint: str | None = None,
    created_by: str = "tester",
    created_at: datetime = NOW,
    scenario_key: str = "",
) -> WorkflowRunRow:
    return plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=project_id,
            scenario_id=None,
            scenario_key=scenario_key,
            scope="required",
            start_phase=None,
            target_phase="indicator_computation",
            recompute_policy="if_changed",
            stop_after_phase=False,
            status=status,  # type: ignore[arg-type]
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="hash",
            idempotency_key=idempotency_key,
            request_fingerprint=request_fingerprint,
            created_by=created_by,
            code_version="v1",
            trace_context=None,
            created_at=created_at,
        )
    )


def _phase(
    plane: SqliteControlPlane,
    workflow_id: str,
    *,
    key: str = "data_preparation",
    position: int = 100,
    status: str = "ready",
) -> PhaseRunRow:
    row = PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow_id,
        phase_key=key,
        phase_version=1,
        position=position,
        status=status,  # type: ignore[arg-type]
        created_at=NOW,
    )
    plane.workflow.create_phases([row])
    return row


def _tasks(
    plane: SqliteControlPlane,
    phase_run_id: str,
    keys: list[str],
    *,
    edges: list[tuple[int, int]] | None = None,
    required: bool = True,
) -> list[TaskRunRow]:
    rows = [
        TaskRunRow(
            id=str(uuid4()),
            phase_run_id=phase_run_id,
            task_key=key,
            task_kind="loader_step",
            node_ref=key,
            required=required,
            status="pending",
            created_at=NOW,
        )
        for key in keys
    ]
    plane.workflow.create_tasks(
        rows, [(rows[a].id, rows[b].id) for a, b in (edges or [])]
    )
    return rows


def _output(
    plane: SqliteControlPlane,
    project_id: str,
    phase_run_id: str,
    *,
    phase_key: str = "data_preparation",
    generation: int = 1,
    fingerprint: str = "fp",
) -> PhaseOutputRow:
    return PhaseOutputRow(
        id=str(uuid4()),
        project_id=project_id,
        scenario_id=None,
        scenario_key="",
        phase_key=phase_key,
        phase_version=1,
        generation=generation,
        phase_run_id=phase_run_id,
        input_fingerprint=fingerprint,
        upstream_output_ids_json=[],
        created_at=NOW,
    )


# --- Workflow creation ------------------------------------------------


def test_only_one_workflow_can_be_in_flight(
    plane: SqliteControlPlane, project: str
) -> None:
    _workflow(plane, project)
    with pytest.raises(ActiveWorkflowExistsError):
        _workflow(plane, project)


def test_an_identical_retry_returns_the_same_workflow(
    plane: SqliteControlPlane, project: str
) -> None:
    """A retried POST must not start a second run.

    This is durable in a way the previous in-memory store was not: the record
    is the workflow row, so a restart between the two calls changes nothing.
    """
    first = _workflow(plane, project, idempotency_key="k-1", request_fingerprint="same")
    second = _workflow(
        plane, project, idempotency_key="k-1", request_fingerprint="same"
    )
    assert second.id == first.id


def test_the_same_key_with_a_different_request_is_a_conflict(
    plane: SqliteControlPlane, project: str
) -> None:
    _workflow(plane, project, idempotency_key="k-1", request_fingerprint="one")
    with pytest.raises(DuplicateIdempotencyKeyError):
        _workflow(plane, project, idempotency_key="k-1", request_fingerprint="two")


def test_find_active_workflow_ignores_terminal_ones(
    plane: SqliteControlPlane, project: str
) -> None:
    workflow = _workflow(plane, project)
    assert plane.workflow.find_active_workflow(project, "") is not None
    plane.workflow.set_workflow_status(workflow.id, status="succeeded")
    assert plane.workflow.find_active_workflow(project, "") is None


def test_workflow_and_phase_plan_are_one_atomic_commit(
    plane: SqliteControlPlane, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash or invalid phase plan cannot leave an empty workflow behind."""
    workflow = WorkflowRunRow(
        id=str(uuid4()),
        project_id=project,
        scenario_id=None,
        scenario_key="",
        scope="required",
        start_phase=None,
        target_phase="indicator_computation",
        recompute_policy="if_changed",
        stop_after_phase=False,
        status="pending",
        config_snapshot_id=None,
        workflow_definition_json={"phases": []},
        workflow_definition_hash="hash",
        idempotency_key=None,
        request_fingerprint=None,
        created_by="tester",
        code_version="v1",
        trace_context=None,
        created_at=NOW,
    )
    phases = [
        PhaseRunRow(
            id=str(uuid4()),
            workflow_run_id=workflow.id,
            phase_key="data_preparation",
            phase_version=1,
            position=100,
            status="pending",
            created_at=NOW,
        ),
        PhaseRunRow(
            id=str(uuid4()),
            workflow_run_id=workflow.id,
            phase_key="indicator_computation",
            phase_version=1,
            position=200,
            status="blocked",
            created_at=NOW,
        ),
    ]

    def crash_before_phase_insert(_phases: list[PhaseRunRow]) -> None:
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(plane.workflow, "create_phases", crash_before_phase_insert)
    with pytest.raises(RuntimeError, match="simulated crash"):
        plane.workflow.create_workflow_with_phases(workflow, phases)

    assert plane.workflow.get_workflow(workflow.id) is None


# --- Advancement claim (ADR D8) ---------------------------------------


def test_only_one_caller_wins_the_advancement_claim(
    plane: SqliteControlPlane, project: str
) -> None:
    """Task-level compare-and-set does not cover this.

    Two completion signals arriving together would otherwise each select and
    launch the same next phase.
    """
    workflow = _workflow(plane, project)
    assert plane.workflow.claim_advance(
        workflow.id, token="t1", boot_id="boot", now=NOW
    )
    assert not plane.workflow.claim_advance(
        workflow.id, token="t2", boot_id="boot", now=NOW
    )


def test_releasing_the_claim_frees_it_for_the_next_signal(
    plane: SqliteControlPlane, project: str
) -> None:
    workflow = _workflow(plane, project)
    plane.workflow.claim_advance(workflow.id, token="t1", boot_id="boot", now=NOW)
    assert plane.workflow.release_advance(workflow.id, token="t1")
    assert plane.workflow.claim_advance(
        workflow.id, token="t2", boot_id="boot", now=NOW
    )


def test_a_foreign_token_cannot_release_the_claim(
    plane: SqliteControlPlane, project: str
) -> None:
    workflow = _workflow(plane, project)
    plane.workflow.claim_advance(workflow.id, token="mine", boot_id="boot", now=NOW)
    assert not plane.workflow.release_advance(workflow.id, token="theirs")


def test_startup_clears_claims_held_by_a_dead_process(
    plane: SqliteControlPlane, project: str
) -> None:
    """A claim from a crashed process would block its workflow forever."""
    workflow = _workflow(plane, project)
    plane.workflow.claim_advance(workflow.id, token="t1", boot_id="old-boot", now=NOW)
    assert plane.workflow.clear_stale_advance_claims(current_boot_id="new-boot") == 1
    assert plane.workflow.claim_advance(
        workflow.id, token="t2", boot_id="new-boot", now=NOW
    )


def test_clearing_stale_claims_spares_this_process(
    plane: SqliteControlPlane, project: str
) -> None:
    workflow = _workflow(plane, project)
    plane.workflow.claim_advance(workflow.id, token="t1", boot_id="live", now=NOW)
    assert plane.workflow.clear_stale_advance_claims(current_boot_id="live") == 0


def test_a_claim_with_no_boot_id_is_still_cleared(
    plane: SqliteControlPlane, project: str
) -> None:
    """``advance_boot_id`` is nullable, and ``NULL <> 'boot'`` is NULL in SQL —
    not true. A claim with no boot id therefore matched no cleanup predicate and
    would have wedged its workflow permanently. Written directly because
    ``claim_advance`` always sets both columns; the schema is what allows this,
    not any code path."""
    workflow = _workflow(plane, project)
    plane.workflow.claim_advance(workflow.id, token="t1", boot_id="old", now=NOW)
    plane._con.execute(  # noqa: SLF001 — reproducing a state no writer produces
        "UPDATE workflow_runs SET advance_boot_id = NULL WHERE id = ?",
        (workflow.id,),
    )

    assert plane.workflow.clear_stale_advance_claims(current_boot_id="new") == 1
    assert plane.workflow.claim_advance(workflow.id, token="t2", boot_id="new", now=NOW)


# --- The persisted frontier (ADR D5) ----------------------------------


def test_dependencies_survive_a_round_trip(
    plane: SqliteControlPlane, project: str
) -> None:
    """Recovery reads these rows and only these rows."""
    phase = _phase(plane, _workflow(plane, project).id)
    tasks = _tasks(plane, phase.id, ["region", "grid"], edges=[(1, 0)])
    assert plane.workflow.list_dependencies(phase.id) == [(tasks[1].id, tasks[0].id)]


def test_an_identical_task_dag_replay_is_a_no_op(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    tasks = _tasks(plane, phase.id, ["region", "grid"], edges=[(1, 0)])
    edges = [(tasks[1].id, tasks[0].id)]

    plane.workflow.create_tasks(tasks, edges)

    assert plane.workflow.list_tasks(phase.id) == sorted(
        tasks, key=lambda task: task.task_key
    )
    assert plane.workflow.list_dependencies(phase.id) == edges


def test_restart_rejects_a_different_task_dag_for_the_same_phase(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    tasks = _tasks(plane, phase.id, ["region"])
    changed = tasks[0].model_copy(update={"node_ref": "different-planner-node"})

    with pytest.raises(ValueError, match="durable DAG"):
        plane.workflow.create_tasks([changed], [])


def test_only_tasks_whose_dependencies_succeeded_become_ready(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    tasks = _tasks(plane, phase.id, ["region", "grid"], edges=[(1, 0)])

    assert plane.workflow.promote_ready_tasks(phase.id) == [tasks[0].id]

    number = plane.workflow.claim_task(
        tasks[0].id, attempt_id=str(uuid4()), token="tok", boot_id="b", now=NOW
    )
    assert number == 1
    plane.workflow.complete_task(tasks[0].id, status="succeeded", token="tok", now=NOW)
    assert plane.workflow.promote_ready_tasks(phase.id) == [tasks[1].id]


def test_a_single_task_is_readable_by_id(
    plane: SqliteControlPlane, project: str
) -> None:
    """The progress adapter reads one task after every transition.

    Doing that through ``list_tasks`` made a phase cost O(tasks²) rows to read
    back what it had just written.
    """
    phase = _phase(plane, _workflow(plane, project).id)
    tasks = _tasks(plane, phase.id, ["region", "grid"])

    stored = plane.workflow.get_task(tasks[1].id)

    assert stored is not None
    assert stored.id == tasks[1].id
    assert stored.task_key == "grid"
    assert stored.status == "pending"


def test_terminal_task_persists_versioned_performance_metrics(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    task = _tasks(plane, phase.id, ["region"])[0]
    metrics = TaskPerformanceMetrics(
        wall_seconds=3.5,
        phases={"derive_and_filter": 2.25},
        db_wait_seconds=0.5,
        db_execute_seconds=0.75,
        db_statement_count=4,
        counters={"features": 12},
    )
    plane.workflow.promote_ready_tasks(phase.id)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="owner", boot_id="b", now=NOW
    )

    assert plane.workflow.complete_task(
        task.id,
        status="succeeded",
        token="owner",
        now=NOW,
        performance_json=metrics,
    )

    stored = plane.workflow.get_task(task.id)
    assert stored is not None
    assert stored.performance_json == metrics


def test_a_download_byte_count_is_overwritten_and_read_with_the_task(
    plane: SqliteControlPlane, project: str
) -> None:
    """The panel shows the latest count only, so each write replaces the last;
    a task that downloads nothing reads as having no download."""
    phase = _phase(plane, _workflow(plane, project).id)
    osm, region = _tasks(plane, phase.id, ["osm", "region"])

    plane.workflow.record_task_download(osm.id, bytes_done=1, bytes_total=None)
    plane.workflow.record_task_download(osm.id, bytes_done=120, bytes_total=385)

    stored = plane.workflow.get_task(osm.id)
    assert stored is not None and stored.download is not None
    assert (stored.download.bytes_done, stored.download.bytes_total) == (120, 385)
    listed = {task.task_key: task for task in plane.workflow.list_tasks(phase.id)}
    assert listed["osm"].download == stored.download
    assert listed["region"].download is None


def test_an_unknown_task_id_reads_as_absent(
    plane: SqliteControlPlane, project: str
) -> None:
    """``None``, not a raise: the caller decides what a missing task means."""
    _phase(plane, _workflow(plane, project).id)

    assert plane.workflow.get_task(str(uuid4())) is None


def test_a_task_read_by_id_reflects_its_latest_transition(
    plane: SqliteControlPlane, project: str
) -> None:
    """The point of the read — a stale row would report the state the caller
    just moved away from."""
    phase = _phase(plane, _workflow(plane, project).id)
    tasks = _tasks(plane, phase.id, ["region"])
    plane.workflow.promote_ready_tasks(phase.id)
    plane.workflow.claim_task(
        tasks[0].id, attempt_id=str(uuid4()), token="tok", boot_id="b", now=NOW
    )

    running = plane.workflow.get_task(tasks[0].id)
    assert running is not None and running.status == "running"

    plane.workflow.complete_task(tasks[0].id, status="succeeded", token="tok", now=NOW)

    done = plane.workflow.get_task(tasks[0].id)
    assert done is not None and done.status == "succeeded"


def test_a_dependent_stays_blocked_while_its_dependency_failed(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    tasks = _tasks(plane, phase.id, ["region", "grid"], edges=[(1, 0)])
    plane.workflow.promote_ready_tasks(phase.id)
    plane.workflow.claim_task(
        tasks[0].id, attempt_id=str(uuid4()), token="tok", boot_id="b", now=NOW
    )
    plane.workflow.complete_task(
        tasks[0].id, status="failed", token="tok", now=NOW, error="boom"
    )
    assert plane.workflow.promote_ready_tasks(phase.id) == []


# --- Claiming and stale completion (ADR D14) --------------------------


def test_a_task_is_claimed_by_exactly_one_caller(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    task = _tasks(plane, phase.id, ["region"])[0]
    plane.workflow.promote_ready_tasks(phase.id)

    assert (
        plane.workflow.claim_task(
            task.id, attempt_id=str(uuid4()), token="a", boot_id="b", now=NOW
        )
        == 1
    )
    assert (
        plane.workflow.claim_task(
            task.id, attempt_id=str(uuid4()), token="b", boot_id="b", now=NOW
        )
        is None
    )


def test_a_task_that_is_not_ready_cannot_be_claimed(
    plane: SqliteControlPlane, project: str
) -> None:
    """Only ``ready`` moves to ``running``: a pending task's dependencies have
    not succeeded, so claiming it would run work out of order."""
    phase = _phase(plane, _workflow(plane, project).id)
    task = _tasks(plane, phase.id, ["region"])[0]

    claimed = plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="a", boot_id="b", now=NOW
    )

    assert claimed is None
    stored = plane.workflow.get_task(task.id)
    assert stored is not None and stored.status == "pending"
    assert plane.workflow.get_current_attempt(task.id) is None


def test_tasks_for_an_unknown_phase_are_refused(plane: SqliteControlPlane) -> None:
    """A task DAG belongs to a phase run that exists; none is written otherwise."""
    phase_id = str(uuid4())

    with pytest.raises(Exception, match="FOREIGN KEY constraint failed"):
        _tasks(plane, phase_id, ["region"])

    assert plane.workflow.list_tasks(phase_id) == []


def test_the_claim_opens_the_matching_attempt(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    task = _tasks(plane, phase.id, ["region"])[0]
    plane.workflow.promote_ready_tasks(phase.id)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="tok", boot_id="boot", now=NOW
    )

    attempt = plane.workflow.get_current_attempt(task.id)
    assert attempt is not None
    assert attempt.attempt_number == 1
    assert attempt.execution_token == "tok"
    assert attempt.status == "starting"


def test_a_stale_attempt_cannot_complete_a_retried_task(
    plane: SqliteControlPlane, project: str
) -> None:
    """The delayed-IPC case, and the reason attempts carry a token at all.

    A worker whose attempt was superseded can still deliver a completion. It
    must be rejected, not applied over the attempt that replaced it.
    """
    phase = _phase(plane, _workflow(plane, project).id)
    task = _tasks(plane, phase.id, ["region"])[0]
    plane.workflow.promote_ready_tasks(phase.id)

    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="first", boot_id="b", now=NOW
    )
    plane.workflow.complete_task(
        task.id,
        status="waiting_retry",
        token="first",
        now=NOW,
        next_attempt_at=NOW + timedelta(seconds=2),
    )

    # The retry reconciler promotes it once the backoff elapses, and the second
    # claim supersedes the first attempt.
    assert plane.workflow.promote_due_retries(now=NOW + timedelta(seconds=3)) == [
        task.id
    ]
    assert (
        plane.workflow.claim_task(
            task.id, attempt_id=str(uuid4()), token="second", boot_id="b", now=NOW
        )
        == 2
    )

    # The first worker finally reports in. Its attempt is gone.
    assert not plane.workflow.complete_task(
        task.id, status="succeeded", token="first", now=NOW
    )
    assert plane.workflow.list_tasks(phase.id)[0].status == "running"

    # The attempt that actually owns the task can still complete it.
    assert plane.workflow.complete_task(
        task.id, status="succeeded", token="second", now=NOW
    )
    assert plane.workflow.list_tasks(phase.id)[0].status == "succeeded"


def test_a_completion_with_a_foreign_token_is_rejected(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    task = _tasks(plane, phase.id, ["region"])[0]
    plane.workflow.promote_ready_tasks(phase.id)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="mine", boot_id="b", now=NOW
    )

    assert not plane.workflow.complete_task(
        task.id, status="succeeded", token="theirs", now=NOW
    )
    assert plane.workflow.list_tasks(phase.id)[0].status == "running"


# --- Recovery ---------------------------------------------------------


def test_attempts_from_an_earlier_boot_are_interrupted_not_failed(
    plane: SqliteControlPlane, project: str
) -> None:
    """Replaces the blanket orphan sweep, which failed everything non-terminal
    regardless of who owned it."""
    phase = _phase(plane, _workflow(plane, project).id)
    task = _tasks(plane, phase.id, ["region"])[0]
    plane.workflow.promote_ready_tasks(phase.id)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="tok", boot_id="old", now=NOW
    )

    affected = plane.workflow.interrupt_attempts_from_earlier_boots(
        current_boot_id="new", now=NOW
    )
    assert affected == [task.id]
    attempt = plane.workflow.get_current_attempt(task.id)
    assert attempt is not None
    assert attempt.status == "interrupted"


def test_attempts_owned_by_this_boot_are_left_alone(
    plane: SqliteControlPlane, project: str
) -> None:
    """A live in-process attempt must survive a periodic reconciliation pass."""
    phase = _phase(plane, _workflow(plane, project).id)
    task = _tasks(plane, phase.id, ["region"])[0]
    plane.workflow.promote_ready_tasks(phase.id)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="tok", boot_id="live", now=NOW
    )

    assert (
        plane.workflow.interrupt_attempts_from_earlier_boots(
            current_boot_id="live", now=NOW
        )
        == []
    )


# --- Publication and invalidation (ADR D12, §22) ----------------------


def test_publishing_sets_the_current_pointer(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    output = _output(plane, project, phase.id)
    plane.phase_output.publish(output, invalidates=[], now=NOW)

    current = plane.phase_output.get_current(project, "", "data_preparation")
    assert current is not None
    assert current.current_output_id == output.id
    assert current.stale_since is None


def test_publishing_is_idempotent_on_the_phase_run(
    plane: SqliteControlPlane, project: str
) -> None:
    """The crash boundary between the project marker and this commit.

    A reconciler that finds the marker and retries must return the existing
    output, not mint a second generation.
    """
    phase = _phase(plane, _workflow(plane, project).id)
    first = plane.phase_output.publish(
        _output(plane, project, phase.id), invalidates=[], now=NOW
    )
    second = plane.phase_output.publish(
        _output(plane, project, phase.id, generation=2), invalidates=[], now=NOW
    )
    assert second.id == first.id
    assert second.generation == 1


def test_publishing_marks_descendants_stale_with_a_cause(
    plane: SqliteControlPlane, project: str
) -> None:
    workflow = _workflow(plane, project)
    data_phase = _phase(plane, workflow.id, key="data_preparation", position=100)
    indicator_phase = _phase(
        plane, workflow.id, key="indicator_computation", position=200
    )
    plane.phase_output.publish(
        _output(plane, project, indicator_phase.id, phase_key="indicator_computation"),
        invalidates=[],
        now=NOW,
    )
    upstream = plane.phase_output.publish(
        _output(plane, project, data_phase.id),
        invalidates=["indicator_computation"],
        now=NOW,
    )

    downstream = plane.phase_output.get_current(project, "", "indicator_computation")
    assert downstream is not None
    assert downstream.stale_since is not None
    assert downstream.invalidated_by_output_id == upstream.id
    assert downstream.invalidation_reason == "upstream_generation_changed"
    # The output itself is untouched — history is never rewritten.
    assert plane.phase_output.get_output(downstream.current_output_id) is not None


def test_a_republished_phase_becomes_current_again(
    plane: SqliteControlPlane, project: str
) -> None:
    workflow = _workflow(plane, project)
    first_phase = _phase(plane, workflow.id, key="data_preparation", position=100)
    plane.phase_output.publish(
        _output(plane, project, first_phase.id), invalidates=[], now=NOW
    )
    plane.workflow.set_workflow_status(workflow.id, status="succeeded")

    second = _workflow(plane, project)
    second_phase = _phase(plane, second.id, key="data_preparation", position=100)
    generation = plane.phase_output.next_generation(project, "", "data_preparation")
    assert generation == 2
    plane.phase_output.publish(
        _output(plane, project, second_phase.id, generation=generation),
        invalidates=[],
        now=NOW,
    )

    current = plane.phase_output.get_current(project, "", "data_preparation")
    assert current is not None
    assert current.generation == 2


def test_a_failed_same_input_rerun_restores_dependent_serving_outputs(
    plane: SqliteControlPlane, project: str
) -> None:
    """A retained generation is hidden during recompute and restored on failure."""
    workflow = _workflow(plane, project)
    good = _phase(plane, workflow.id, key="data_preparation", position=100)
    published = plane.phase_output.publish(
        _output(plane, project, good.id), invalidates=[], now=NOW
    )
    indicators = _phase(plane, workflow.id, key="indicator_computation", position=200)
    indicator_output = plane.phase_output.publish(
        _output(
            plane,
            project,
            indicators.id,
            phase_key="indicator_computation",
        ),
        invalidates=[],
        now=NOW,
    )
    plane.workflow.set_workflow_status(workflow.id, status="succeeded")

    rerun = _workflow(plane, project)
    assert plane.phase_output.invalidate_current(
        project,
        "",
        "indicator_computation",
        now=NOW,
        reason="upstream_refresh_pending",
        workflow_run_id=rerun.id,
    )
    hidden = plane.phase_output.get_current(project, "", "indicator_computation")
    assert hidden is not None and hidden.stale_since is not None

    assert plane.phase_output.restore_workflow_invalidations(rerun.id, now=NOW) == 1

    current = plane.phase_output.get_current(project, "", "data_preparation")
    assert current is not None
    assert current.current_output_id == published.id
    assert current.stale_since is None
    restored = plane.phase_output.get_current(project, "", "indicator_computation")
    assert restored is not None
    assert restored.current_output_id == indicator_output.id
    assert restored.stale_since is None


def test_changed_input_invalidation_cannot_be_restored(
    plane: SqliteControlPlane, project: str
) -> None:
    workflow = _workflow(plane, project)
    phase = _phase(plane, workflow.id, key="indicator_computation", position=100)
    plane.phase_output.publish(
        _output(plane, project, phase.id, phase_key="indicator_computation"),
        invalidates=[],
        now=NOW,
    )
    plane.workflow.set_workflow_status(workflow.id, status="succeeded")
    rerun = _workflow(plane, project)

    assert plane.phase_output.invalidate_current(
        project,
        "",
        "indicator_computation",
        now=NOW,
        reason="upstream_inputs_changed",
    )
    assert plane.phase_output.restore_workflow_invalidations(rerun.id, now=NOW) == 0
    current = plane.phase_output.get_current(project, "", "indicator_computation")
    assert current is not None and current.stale_since is not None


# --- Phase lifecycle --------------------------------------------------


def test_starting_a_phase_stamps_its_fingerprint(
    plane: SqliteControlPlane, project: str
) -> None:
    """Stamped once, never recomputed — the defect this replaces re-derived a
    historical fingerprint with whatever code was reading it."""
    phase = _phase(plane, _workflow(plane, project).id)
    assert plane.workflow.claim_phase_start(phase.id, now=NOW, fingerprint="fp-1")

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "running"
    assert stored.actual_input_fingerprint == "fp-1"


def test_a_phase_can_only_be_started_once(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    assert plane.workflow.claim_phase_start(phase.id, now=NOW, fingerprint="fp")
    assert not plane.workflow.claim_phase_start(phase.id, now=NOW, fingerprint="fp")


def test_a_terminal_phase_cannot_be_completed_twice(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    plane.workflow.claim_phase_start(phase.id, now=NOW, fingerprint="fp")
    assert plane.workflow.complete_phase(phase.id, status="succeeded", now=NOW)
    assert not plane.workflow.complete_phase(phase.id, status="failed", now=NOW)


def _left_mid_flight(plane: SqliteControlPlane, project: str) -> tuple[str, list[str]]:
    """A phase with one step done, one running, one waiting to retry and one that
    never started: what an executor that died, or could not be started again,
    leaves behind."""
    phase = _phase(plane, _workflow(plane, project).id)
    plane.workflow.claim_phase_start(phase.id, now=NOW, fingerprint="fp")
    done, running, retrying, waiting = _tasks(
        plane, phase.id, ["region", "ndvi_year", "osm", "network"]
    )
    plane.workflow.promote_ready_tasks(phase.id)
    for task, token in ((done, "a"), (running, "b"), (retrying, "c")):
        plane.workflow.claim_task(
            task.id, attempt_id=str(uuid4()), token=token, boot_id="boot", now=NOW
        )
    plane.workflow.complete_task(done.id, status="succeeded", token="a", now=NOW)
    plane.workflow.complete_task(
        retrying.id,
        status="waiting_retry",
        token="c",
        now=NOW,
        next_attempt_at=NOW + timedelta(minutes=5),
    )
    return phase.id, [done.id, running.id, retrying.id, waiting.id]


def _statuses(plane: SqliteControlPlane, phase_run_id: str) -> dict[str, str]:
    return {
        task.task_key: task.status for task in plane.workflow.list_tasks(phase_run_id)
    }


@pytest.mark.parametrize("status", ["failed", "unavailable"])
def test_a_phase_that_stops_leaves_no_step_running_or_waiting(
    plane: SqliteControlPlane, project: str, status: str
) -> None:
    """Whatever ends the phase: a worker that died, a relaunch that could not be
    made, a launcher that raised. A step left ``running`` under a stopped phase
    was shown spinning for as long as anyone looked."""
    phase_id, (_, running, _, waiting) = _left_mid_flight(plane, project)
    later = NOW + timedelta(minutes=17)

    assert plane.workflow.complete_phase(
        phase_id,
        status=status,  # type: ignore[arg-type]
        now=later,
        error="no executor",
    )

    assert _statuses(plane, phase_id) == {
        "region": "succeeded",
        # begun and not finished
        "ndvi_year": "failed",
        "osm": "failed",
        # never begun
        "network": "skipped",
    }
    cut = plane.workflow.get_task(running)
    assert cut is not None and cut.completed_at == later
    assert cut.error == "the phase stopped before this step finished"
    assert cut.next_attempt_at is None
    never = plane.workflow.get_task(waiting)
    assert never is not None and never.completed_at == later
    assert never.error == "the phase stopped before this step started"
    # its attempt is closed too, and a late answer from it changes nothing
    attempt = plane.workflow.get_current_attempt(running)
    assert attempt is not None and attempt.status == "interrupted"
    assert not plane.workflow.complete_task(
        running, status="succeeded", token="b", now=later
    )
    assert _statuses(plane, phase_id)["ndvi_year"] == "failed"


def test_a_cancelled_phase_cancels_what_it_had_not_finished(
    plane: SqliteControlPlane, project: str
) -> None:
    phase_id, _ = _left_mid_flight(plane, project)
    assert plane.workflow.complete_phase(phase_id, status="cancelled", now=NOW)
    assert _statuses(plane, phase_id) == {
        "region": "succeeded",
        "ndvi_year": "cancelled",
        "osm": "cancelled",
        "network": "cancelled",
    }


def test_stopping_a_phase_keeps_what_a_step_already_said_and_spares_its_siblings(
    plane: SqliteControlPlane, project: str
) -> None:
    workflow = _workflow(plane, project)
    phase = _phase(plane, workflow.id)
    sibling = _phase(plane, workflow.id, key="indicator_computation", position=200)
    plane.workflow.claim_phase_start(phase.id, now=NOW, fingerprint="fp")
    retrying, blocked = _tasks(plane, phase.id, ["osm", "network"], edges=[(1, 0)])
    (other,) = _tasks(plane, sibling.id, ["walkability"])
    plane.workflow.promote_ready_tasks(phase.id)
    plane.workflow.claim_task(
        retrying.id, attempt_id=str(uuid4()), token="t", boot_id="boot", now=NOW
    )
    plane.workflow.complete_task(
        retrying.id,
        status="waiting_retry",
        token="t",
        now=NOW,
        error="the catalogue timed out",
        next_attempt_at=NOW + timedelta(minutes=5),
    )

    assert plane.workflow.complete_phase(phase.id, status="failed", now=NOW)

    kept = plane.workflow.get_task(retrying.id)
    # why it was waiting says more than that its phase stopped
    assert kept is not None and (kept.status, kept.error) == (
        "failed",
        "the catalogue timed out",
    )
    # a step behind another one never began
    assert _statuses(plane, phase.id)["network"] == "skipped"
    # another phase's steps are not this phase's to settle
    untouched = plane.workflow.get_task(other.id)
    assert untouched is not None and untouched.status == "pending"


def test_a_cancelled_phase_closes_its_open_attempts_as_cancelled(
    plane: SqliteControlPlane, project: str
) -> None:
    phase_id, (_, running, _, _) = _left_mid_flight(plane, project)
    assert plane.workflow.complete_phase(phase_id, status="cancelled", now=NOW)
    attempt = plane.workflow.get_current_attempt(running)
    assert attempt is not None and attempt.status == "cancelled"


def test_a_phase_that_succeeds_or_was_already_settled_touches_no_step(
    plane: SqliteControlPlane, project: str
) -> None:
    phase_id, _ = _left_mid_flight(plane, project)
    before = _statuses(plane, phase_id)
    # a success says nothing of steps: its executor settled them
    assert plane.workflow.complete_phase(phase_id, status="succeeded", now=NOW)
    assert _statuses(plane, phase_id) == before
    # and a second verdict on a settled phase is refused whole
    assert not plane.workflow.complete_phase(phase_id, status="failed", now=NOW)
    assert _statuses(plane, phase_id) == before


def test_warnings_ride_on_a_succeeded_phase(
    plane: SqliteControlPlane, project: str
) -> None:
    """ADR D6: an optional-task failure is data on a succeeded phase, not a
    fourth success-ish status."""
    phase = _phase(plane, _workflow(plane, project).id)
    plane.workflow.claim_phase_start(phase.id, now=NOW, fingerprint="fp")
    plane.workflow.complete_phase(
        phase.id,
        status="succeeded",
        now=NOW,
        warning_count=1,
        warning_summary_json={"skipped": ["gtfs"]},
    )

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "succeeded"
    assert stored.warning_count == 1
    assert stored.warning_summary_json == {"skipped": ["gtfs"]}


def test_unresolved_publications_are_discoverable(
    plane: SqliteControlPlane, project: str
) -> None:
    """What the reconciler scans after a crash mid-publication."""
    phase = _phase(plane, _workflow(plane, project).id)
    plane.workflow.set_publication_status(phase.id, status="marker_committed")

    unresolved = plane.workflow.list_unresolved_publications()
    assert [p.id for p in unresolved] == [phase.id]

    plane.workflow.set_publication_status(
        phase.id, status="published", expected="marker_committed"
    )
    assert plane.workflow.list_unresolved_publications() == []


def test_publication_status_uses_compare_and_set(
    plane: SqliteControlPlane, project: str
) -> None:
    phase = _phase(plane, _workflow(plane, project).id)
    assert not plane.workflow.set_publication_status(
        phase.id, status="published", expected="marker_committed"
    )


def test_non_terminal_workflows_are_listed_for_resume(
    plane: SqliteControlPlane, project: str
) -> None:
    workflow = _workflow(plane, project)
    assert [w.id for w in plane.workflow.list_non_terminal_workflows()] == [workflow.id]
    plane.workflow.set_workflow_status(workflow.id, status="succeeded")
    assert plane.workflow.list_non_terminal_workflows() == []


def test_workflow_status_is_compare_and_set(
    plane: SqliteControlPlane, project: str
) -> None:
    workflow = _workflow(plane, project)
    assert not plane.workflow.set_workflow_status(
        workflow.id, status="succeeded", expected="pending"
    )
    assert plane.workflow.set_workflow_status(
        workflow.id, status="succeeded", expected="running"
    )


def test_a_terminal_task_row_is_immutable(
    plane: SqliteControlPlane, project: str
) -> None:
    """A relaunch re-executes settled tasks only to rebuild in-memory state.

    Its completion arrives with the still-current attempt token, so the token
    fence alone would let it flip a terminal row — failed back to succeeded
    silently grants exhausted retries another attempt, and succeeded to failed
    destroys the resume frontier recovery relies on."""
    phase = _phase(plane, _workflow(plane, project).id)
    tasks = _tasks(plane, phase.id, ["region"])
    plane.workflow.promote_ready_tasks(phase.id)
    plane.workflow.claim_task(
        tasks[0].id, attempt_id=str(uuid4()), token="tok", boot_id="b", now=NOW
    )
    plane.workflow.complete_task(
        tasks[0].id, status="failed", token="tok", now=NOW, error="exhausted"
    )

    assert not plane.workflow.complete_task(
        tasks[0].id, status="succeeded", token="tok", now=NOW
    ), "the token still matches, but the row is terminal"

    stored = plane.workflow.list_tasks(phase.id)[0]
    assert stored.status == "failed"
    assert stored.error == "exhausted"


# --- Actor activity ---------------------------------------------------


@pytest.mark.contract
def test_actor_activity_aggregates_per_actor(
    plane: SqliteControlPlane, project: str
) -> None:
    """One GROUP BY for the whole plane, not a query per row of the
    administration console's user table.

    ``created_by`` is the auth user id, so this is what attributes run activity
    to an account without a join the storage layout cannot express.
    """
    later = NOW + timedelta(hours=3)
    # Terminal, so the partial unique index on active workflows allows several
    # per project — the aggregate is about history, not what is in flight.
    _workflow(plane, project, created_by="ada", status="succeeded")
    _workflow(plane, project, created_by="ada", status="succeeded", created_at=later)
    _workflow(plane, project, created_by="grace", status="succeeded")

    by_actor = {row.created_by: row for row in plane.workflow.list_actor_activity()}

    assert by_actor["ada"].workflow_runs == 2
    assert by_actor["grace"].workflow_runs == 1
    assert by_actor["ada"].last_run_at == later, "the LATEST run, not the first"


@pytest.mark.contract
def test_actor_activity_is_empty_before_any_run(plane: SqliteControlPlane) -> None:
    """An installation nobody has run anything on. The console renders zero,
    not a missing key it has to guess about."""

    assert plane.workflow.list_actor_activity() == []
