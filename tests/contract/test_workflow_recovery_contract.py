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
from ghsci.workflow.engine import WorkflowExecutionEngine
from ghsci.workflow.recovery import WorkflowReconciler
from ghsci.workflow.registry import build_default_registry
from ghsci.workflow.retry import RetryPolicy

pytestmark = pytest.mark.contract

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
DATA = "data_preparation"
THIS_BOOT = "boot-2"
DEAD_BOOT = "boot-1"


def _impl() -> dict[str, Any]:
    return {
        "planner": lambda **kwargs: None,
        "launcher": lambda **kwargs: None,
        "fingerprint": lambda **kwargs: "fp",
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
        events=plane.workflow_event,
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
        policy=RetryPolicy(max_attempts=3, jitter=False),
        now=lambda: NOW,
    )


@pytest.fixture
def project(plane: SqliteControlPlane) -> str:
    pid = str(uuid4())
    plane.project_config.save_draft(pid, name="LP", codename="lp", config={})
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
            force=False,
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


def test_the_interrupted_attempt_is_recorded_as_interrupted(
    plane: SqliteControlPlane, reconciler: WorkflowReconciler, project: str
) -> None:
    """Not 'failed'. The distinction is what the retry decision reads."""
    _, _, task = _running_phase_with_task(plane, project)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="t", boot_id=DEAD_BOOT, now=NOW
    )

    reconciler.on_startup()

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
        policy=RetryPolicy(max_attempts=1, jitter=False),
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
            force=False,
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


def test_the_periodic_sweep_promotes_due_retries(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project: str,
) -> None:
    later = NOW + timedelta(seconds=10)
    reconciler = WorkflowReconciler(
        workflows=plane.workflow,
        engine=engine,
        boot_id=THIS_BOOT,
        now=lambda: later,
    )
    _, phase, task = _running_phase_with_task(plane, project)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="t", boot_id=THIS_BOOT, now=NOW
    )
    plane.workflow.complete_task(
        task.id,
        status="waiting_retry",
        token="t",
        now=NOW,
        next_attempt_at=NOW + timedelta(seconds=2),
    )

    report = reconciler.periodically()

    assert report.promoted_retries == 1
    assert _status(plane, phase.id, task.id) == "ready"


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


def test_a_retry_that_is_not_yet_due_stays_waiting(
    plane: SqliteControlPlane, reconciler: WorkflowReconciler, project: str
) -> None:
    _, phase, task = _running_phase_with_task(plane, project)
    plane.workflow.claim_task(
        task.id, attempt_id=str(uuid4()), token="t", boot_id=THIS_BOOT, now=NOW
    )
    plane.workflow.complete_task(
        task.id,
        status="waiting_retry",
        token="t",
        now=NOW,
        next_attempt_at=NOW + timedelta(minutes=5),
    )

    assert reconciler.periodically().promoted_retries == 0
    assert _status(plane, phase.id, task.id) == "waiting_retry"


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
