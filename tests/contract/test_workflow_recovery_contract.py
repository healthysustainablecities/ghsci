"""Tier 3 — restart recovery against a real control plane.

The behaviour being replaced was a single
``UPDATE ... WHERE status IN ('pending','running')`` with no predicate on
project, host or age, run on every startup. It failed every in-flight run
regardless of who owned it or whether the work had finished.

So these tests are mostly about what must *survive*: a task whose owner died
but whose attempts remain, a live attempt owned by this process, and an output
the project database already holds.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.interfaces.workflow import PhaseRunRow, TaskRunRow, WorkflowRunRow
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.transaction import execute
from ghsci.workflow.engine import WorkflowExecutionEngine
from ghsci.workflow.recovery import WorkflowReconciler
from ghsci.workflow.registry import build_default_registry

pytestmark = pytest.mark.contract

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
DATA = "data_preparation"
THIS_BOOT = "boot-2"
DEAD_BOOT = "boot-1"


def _impl() -> dict[str, Any]:
    return {
        "output_validator": lambda **kwargs: None,
    }


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    instance = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def started() -> list[str]:
    return []


@pytest.fixture
def engine(plane: SqliteControlPlane, started: list[str]) -> WorkflowExecutionEngine:
    return WorkflowExecutionEngine(
        workflows=plane.workflow,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        launch=lambda request: started.append(request.phase.phase_key),
        boot_id=THIS_BOOT,
        now=lambda: NOW,
    )


@pytest.fixture
def reconciler(
    plane: SqliteControlPlane, engine: WorkflowExecutionEngine
) -> WorkflowReconciler:
    return WorkflowReconciler(
        workflows=plane.workflow,
        engine=engine,
        boot_id=THIS_BOOT,
        now=lambda: NOW,
    )


@pytest.fixture
def project(plane: SqliteControlPlane) -> str:
    pid = str(uuid4())
    plane.project_config.save_draft(
        pid, name="LP", codename="lp", config={}, create_if_absent=True
    )
    return pid


def _running_phase_with_task(
    plane: SqliteControlPlane, project_id: str
) -> tuple[WorkflowRunRow, PhaseRunRow, TaskRunRow]:
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=project_id,
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase=DATA,
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="running",
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="tester",
            code_version="v1",
            trace_context=None,
            created_at=NOW,
        )
    )
    phase = PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow.id,
        phase_key=DATA,
        phase_version=1,
        position=100,
        status="running",
        created_at=NOW,
    )
    plane.workflow.create_phases([phase])
    task = TaskRunRow(
        id=str(uuid4()),
        phase_run_id=phase.id,
        task_key="region",
        task_kind="loader_step",
        node_ref="region",
        required=True,
        status="pending",
        created_at=NOW,
    )
    plane.workflow.create_tasks([task], [])
    plane.workflow.promote_ready_tasks(phase.id)
    return workflow, phase, task


def _status(plane: SqliteControlPlane, phase_id: str, task_id: str) -> str:
    tasks = {t.id: t for t in plane.workflow.list_tasks(phase_id)}
    return tasks[task_id].status


# --- What must survive ------------------------------------------------


def test_a_task_abandoned_by_a_dead_process_is_requeued_not_failed(
    plane: SqliteControlPlane,
    reconciler: WorkflowReconciler,
    project: str,
) -> None:
    """The whole point.

    The work did not fail; the process carrying it died. Failing it
    unconditionally is what made a restart destroy in-flight work.
    """
    _, phase, task = _running_phase_with_task(plane, project)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="t", boot_id=DEAD_BOOT, now=NOW
    )

    report = reconciler.on_startup()

    assert report.interrupted_tasks == 1
    assert report.requeued_tasks == 1
    assert report.failed_tasks == 0
    assert _status(plane, phase.id, task.id) == "ready"
    # Not 'failed': the distinction is what the retry decision reads.
    attempt = plane.workflow.get_current_attempt(task.id)
    assert attempt is not None
    assert attempt.status == "interrupted"


def test_an_attempt_owned_by_this_process_is_left_alone(
    plane: SqliteControlPlane,
    reconciler: WorkflowReconciler,
    project: str,
) -> None:
    """A live attempt must not be swept.

    This is the case the old blanket UPDATE could not express at all.
    """
    _, phase, task = _running_phase_with_task(plane, project)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="t", boot_id=THIS_BOOT, now=NOW
    )

    report = reconciler.on_startup()

    assert report.interrupted_tasks == 0
    assert _status(plane, phase.id, task.id) == "running"


def test_a_task_whose_attempts_are_exhausted_fails(
    plane: SqliteControlPlane, engine: WorkflowExecutionEngine, project: str
) -> None:
    """Requeueing forever would turn a crash loop into an infinite one."""
    reconciler = WorkflowReconciler(
        workflows=plane.workflow,
        engine=engine,
        boot_id=THIS_BOOT,
        max_task_attempts=1,
        now=lambda: NOW,
    )
    _, phase, task = _running_phase_with_task(plane, project)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="t", boot_id=DEAD_BOOT, now=NOW
    )

    report = reconciler.on_startup()

    assert report.failed_tasks == 1
    assert report.requeued_tasks == 0
    assert _status(plane, phase.id, task.id) == "failed"


def test_a_task_that_finished_before_its_owner_died_is_untouched(
    plane: SqliteControlPlane, reconciler: WorkflowReconciler, project: str
) -> None:
    """Its completion landed. Recovering it would undo committed work."""
    _, phase, task = _running_phase_with_task(plane, project)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="t", boot_id=DEAD_BOOT, now=NOW
    )
    plane.workflow.complete_task(task.id, status="succeeded", token="t", now=NOW)

    reconciler.on_startup()

    assert _status(plane, phase.id, task.id) == "succeeded"


def test_startup_resumes_non_terminal_workflows(
    plane: SqliteControlPlane,
    reconciler: WorkflowReconciler,
    started: list[str],
    project: str,
) -> None:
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
            status="pending",
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="tester",
            code_version="v1",
            trace_context=None,
            created_at=NOW,
        )
    )
    plane.workflow.create_phases(
        [
            PhaseRunRow(
                id=str(uuid4()),
                workflow_run_id=workflow.id,
                phase_key=DATA,
                phase_version=1,
                position=100,
                status="pending",
                created_at=NOW,
            )
        ]
    )

    report = reconciler.on_startup()

    assert report.resumed_workflows == 1
    assert started == [DATA]


def test_an_unresolved_publication_is_reported_when_no_publisher_is_configured(
    plane: SqliteControlPlane, reconciler: WorkflowReconciler, project: str
) -> None:
    """Loud rather than silent.

    An unfinished publication means a project database holds an output the
    control plane does not know about, and its descendants look current.
    """
    _, phase, _ = _running_phase_with_task(plane, project)
    plane.workflow.set_publication_status(phase.id, status="marker_committed")

    report = reconciler.on_startup()

    assert report.notes
    assert "unresolved publications" in report.notes[0]


# --- The periodic sweep -----------------------------------------------


def test_the_periodic_sweep_never_interrupts_a_live_attempt(
    plane: SqliteControlPlane, reconciler: WorkflowReconciler, project: str
) -> None:
    """Deliberately narrower than startup.

    Without a heartbeat, an in-process indicator attempt that is genuinely
    running looks exactly like one that was abandoned — and this process is
    still alive, so sweeping would kill live work.
    """
    _, phase, task = _running_phase_with_task(plane, project)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="t", boot_id=DEAD_BOOT, now=NOW
    )

    report = reconciler.periodically()

    assert report.interrupted_tasks == 0
    assert _status(plane, phase.id, task.id) == "running"


def test_a_clean_startup_reports_nothing(
    plane: SqliteControlPlane, reconciler: WorkflowReconciler
) -> None:
    report = reconciler.on_startup()
    assert not report.touched_anything


def test_a_phase_whose_process_died_does_not_run_forever(
    plane: SqliteControlPlane,
    reconciler: WorkflowReconciler,
    project: str,
    started: list[str],
) -> None:
    """The stuck-workflow case, seen live.

    An API restart mid-ingest left a phase `running` with five succeeded tasks
    and no process anywhere. advance() reads a running phase as "something is
    working on this, its completion will call back" — and for an abandoned
    phase that callback never comes, so the workflow ran forever.

    At startup there is nothing to be wrong about: this deployment runs one API
    process and it has just started, so a running phase has no executor.
    """
    workflow, phase, _task = _running_phase_with_task(plane, project)

    report = reconciler.on_startup()

    assert report.abandoned_phases == 1
    assert report.relaunched_phases == 1
    assert started == [DATA]
    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "ready", "the fake launcher leaves the claimed phase ready"
    workflow_row = plane.workflow.get_workflow(workflow.id)
    assert workflow_row is not None
    assert workflow_row.status == "running", (
        "the durable workflow continues automatically"
    )


def test_a_restart_does_not_resurrect_a_cancelled_workflow(
    plane: SqliteControlPlane,
    reconciler: WorkflowReconciler,
    project: str,
    started: list[str],
) -> None:
    """Crash between POST /cancel and the executor's settle.

    The workflow is durably `cancelling` with its phase still `running`.
    Startup used to reset that phase to `ready` and relaunch it — the
    cancelled ingest ran to completion and the workflow reported succeeded.
    The user's cancellation is an instruction, not a suggestion.
    """
    workflow, phase, _task = _running_phase_with_task(plane, project)
    plane.workflow.set_workflow_status(workflow.id, status="cancelling")

    report = reconciler.on_startup()

    assert started == [], "nothing is relaunched"
    assert report.relaunched_phases == 0
    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "cancelled"
    # its steps with it: the one a restart had put back in line is not left ready
    left = {task.status for task in plane.workflow.list_tasks(stored.id)}
    assert left <= {"succeeded", "cancelled"}, left
    workflow_row = plane.workflow.get_workflow(workflow.id)
    assert workflow_row is not None
    assert workflow_row.status == "cancelled"


def test_a_phase_dying_mid_cancel_settles_cancelled(
    plane: SqliteControlPlane,
    reconciler: WorkflowReconciler,
    project: str,
    started: list[str],
) -> None:
    """The executor acknowledged the cancel (phase `cancelling`) and then the
    process died — with the workflow row still `running` (the crash landed
    between the two writes). The work must stay stopped either way, and
    ``reset_phase_for_resume`` must refuse to make it ready again."""
    workflow, phase, _task = _running_phase_with_task(plane, project)
    execute(
        plane.workflow._con,  # noqa: SLF001
        "UPDATE phase_runs SET status = 'cancelling' WHERE id = ?",
        (phase.id,),
    )

    assert not plane.workflow.reset_phase_for_resume(phase.id)

    report = reconciler.on_startup()

    assert started == []
    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "cancelled"
    assert report.relaunched_phases == 0
    workflow_row = plane.workflow.get_workflow(workflow.id)
    assert workflow_row is not None
    assert workflow_row.status == "cancelled"


def test_startup_leaves_the_phase_of_a_busy_project_to_the_sweep(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project: str,
    started: list[str],
    tmp_path: Path,
) -> None:
    """A worker can outlive the API that started it. Relaunching beside it fails
    on the lease and used to fail the whole workflow; the phase waits instead,
    and starts once the worker is gone. A page read meanwhile by this API, which
    keeps the project open, does not hold it up: a launch closes that."""
    from ghsci.storage.project_lease import ProjectDbLease, owned_elsewhere
    from ghsci.workflow.recovery import STRANDED_READY_GRACE

    clock = [NOW]
    path = tmp_path / "project.duckdb"
    worker = ProjectDbLease(path, role="worker")
    worker.acquire()
    reconciler = WorkflowReconciler(
        workflows=plane.workflow,
        engine=engine,
        boot_id=THIS_BOOT,
        is_project_busy=lambda _project_id: owned_elsewhere(path),
        now=lambda: clock[0],
    )
    workflow, phase, _task = _running_phase_with_task(plane, project)

    assert reconciler.on_startup().relaunched_phases == 0
    assert started == []
    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert (stored.status, stored.relaunch_attempts) == ("ready", 0)
    workflow_row = plane.workflow.get_workflow(workflow.id)
    assert workflow_row is not None
    assert workflow_row.status == "running"

    worker.release()
    with ProjectDbLease(path, role="api"):
        reconciler.periodically()
        clock[0] += STRANDED_READY_GRACE
        assert reconciler.periodically().relaunched_phases == 1
    assert started == [DATA]


def test_a_cancel_while_no_one_runs_the_phase_settles_at_once(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project: str,
    started: list[str],
) -> None:
    """After a restart the phase waits for its project, ready and with nobody to
    acknowledge a cancel: the workflow stayed "cancelling" and refused new runs."""
    reconciler = WorkflowReconciler(
        workflows=plane.workflow,
        engine=engine,
        boot_id=THIS_BOOT,
        is_project_busy=lambda _project_id: True,
        now=lambda: NOW,
    )
    workflow, phase, _task = _running_phase_with_task(plane, project)
    reconciler.on_startup()

    assert plane.workflow.request_cancel(workflow.id)
    engine.advance(workflow.id)

    row, settled = (
        plane.workflow.get_workflow(workflow.id),
        plane.workflow.get_phase(phase.id),
    )
    assert row is not None and row.status == "cancelled"
    assert settled is not None and settled.status == "cancelled"
    assert started == []


def test_the_periodic_sweep_repairs_a_stranded_ready_phase(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project: str,
    started: list[str],
) -> None:
    """Startup recovery can lose its relaunch (claim contention) and used to
    never retry — the phase sat durably `ready` with no executor, the workflow
    reported running forever, and every new workflow request 409ed. The sweep
    now repairs it continuously; the engine's launched-set keeps it away from
    phases this boot already handed to a launcher, and the grace keeps it away
    from one another process launched a moment ago."""
    from ghsci.workflow.recovery import STRANDED_READY_GRACE

    clock = [NOW]
    reconciler = WorkflowReconciler(
        workflows=plane.workflow,
        engine=engine,
        boot_id=THIS_BOOT,
        now=lambda: clock[0],
    )
    workflow, phase, _task = _running_phase_with_task(plane, project)
    # Simulate the stranded state startup leaves behind on a lost claim.
    plane.workflow.reset_phase_for_resume(phase.id)

    assert reconciler.periodically().relaunched_phases == 0
    clock[0] += STRANDED_READY_GRACE
    report = reconciler.periodically()

    assert started == [DATA]
    assert report.relaunched_phases == 1
    workflow_row = plane.workflow.get_workflow(workflow.id)
    assert workflow_row is not None
    assert workflow_row.status == "running"


def test_another_boots_sweep_never_relaunches_a_phase_it_just_launched(
    plane: SqliteControlPlane, project: str
) -> None:
    """Two API processes on one control plane (observed 2026-10-11: a second
    uvicorn beside a --reload one). Boot A promotes a phase and launches it;
    until A's executor claims it (ready -> running, up to ~6 s) it sits
    `ready`. Boot B's sweep used to read that as stranded — its launched-set
    is per process — and launch it again: two dispatches of one phase, the
    second dying on indicator_result_generation_pkey."""
    clock = [NOW]
    registry = build_default_registry(
        data_preparation=_impl(), indicator_computation=_impl()
    )
    launched_by: dict[str, list[str]] = {"a": [], "b": []}

    def engine_for(boot: str) -> WorkflowExecutionEngine:
        return WorkflowExecutionEngine(
            workflows=plane.workflow,
            registry=registry,
            launch=lambda request: launched_by[boot].append(request.phase.id),
            boot_id=boot,
            now=lambda: clock[0],
        )

    engine_a = engine_for("a")
    sweep_b = WorkflowReconciler(
        workflows=plane.workflow,
        engine=engine_for("b"),
        boot_id="b",
        now=lambda: clock[0],
    )
    workflow, phase, _task = _running_phase_with_task(plane, project)
    execute(
        plane.workflow._con,  # noqa: SLF001
        "UPDATE phase_runs SET status = 'pending' WHERE id = ?",
        (phase.id,),
    )
    execute(
        plane.workflow._con,  # noqa: SLF001
        "UPDATE workflow_runs SET status = 'pending' WHERE id = ?",
        (workflow.id,),
    )

    engine_a.advance(workflow.id)
    assert launched_by["a"] == [phase.id]

    # B's sweep runs every 2 s while A's executor is still starting.
    for _ in range(5):
        report = sweep_b.periodically()
        assert report.relaunched_phases == 0
        clock[0] += timedelta(seconds=2)
    assert launched_by["b"] == []
    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.relaunch_attempts == 0


def test_relaunches_are_bounded_and_end_in_a_visible_failure(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project: str,
    started: list[str],
) -> None:
    """A phase that cannot get an executor is failed after the durable bound,
    not relaunched every 2 seconds forever. Durable: the counter survives the
    crash-loop that would reset an in-memory one."""
    from ghsci.workflow.engine import MAX_RELAUNCH_ATTEMPTS

    workflow, phase, _task = _running_phase_with_task(plane, project)
    plane.workflow.reset_phase_for_resume(phase.id)

    for _ in range(MAX_RELAUNCH_ATTEMPTS):
        assert engine.relaunch_ready_phase(workflow.id)
        # The fake launcher leaves the phase ready — exactly the stranded shape.

    assert not engine.relaunch_ready_phase(workflow.id)

    stored = plane.workflow.get_phase(phase.id)
    assert stored is not None
    assert stored.status == "failed"
    assert stored.error is not None and "no executor" in stored.error
    workflow_row = plane.workflow.get_workflow(workflow.id)
    assert workflow_row is not None
    assert workflow_row.status == "failed"
    # and it is not left stopped over a step that reads as about to run: this path
    # settled no task, so the panel showed one at work under a stopped phase
    left = {task.status for task in plane.workflow.list_tasks(phase.id)}
    assert left <= {"succeeded", "failed", "skipped", "cancelled"}, left
