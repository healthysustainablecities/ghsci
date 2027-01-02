"""Tier 3 — ``executor.max_concurrent_applies`` queues, it does not fail (§8.4).

The whole value of the cap is that a fifth simultaneous apply *waits* instead
of either OOM-killing the box or being rejected with an error the user did not
cause. So the claims here are about what a declined phase looks like in stored
state: still ``pending``, workflow untouched, no relaunch attempt spent — the
three things that distinguish "queued" from "quietly broken".

Run against real SQLite for the same reason the engine's own contract suite is:
a fake repository would agree with whatever the engine believed about the rows.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.interfaces.workflow import PhaseRunRow, WorkflowRunRow
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.engine import LaunchRequest, WorkflowExecutionEngine
from ghsci.workflow.registry import build_default_registry

pytestmark = pytest.mark.contract

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
DATA = "data_preparation"
INDICATORS = "indicator_computation"
REPORT = "report_generation"


def _impl() -> dict[str, Any]:
    return {
        "output_validator": lambda **kwargs: None,
    }


class _Capacity:
    """A settable admission gate standing in for the worker supervisor."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.live = 0
        self.asked: list[str] = []

    def __call__(
        self, phase_key: str, _project_id: str, _launching: frozenset[str]
    ) -> bool:
        self.asked.append(phase_key)
        return self.live < self.limit


class _Launcher:
    def __init__(self, capacity: _Capacity) -> None:
        self.capacity = capacity
        self.started: list[str] = []

    def __call__(self, request: LaunchRequest) -> None:
        self.started.append(request.workflow.id)
        # A real launcher spawns a subprocess that the supervisor then counts.
        self.capacity.live += 1


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    instance = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def capacity() -> _Capacity:
    return _Capacity(limit=3)


@pytest.fixture
def launcher(capacity: _Capacity) -> _Launcher:
    return _Launcher(capacity)


@pytest.fixture
def engine(
    plane: SqliteControlPlane, launcher: _Launcher, capacity: _Capacity
) -> WorkflowExecutionEngine:
    return WorkflowExecutionEngine(
        workflows=plane.workflow,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        launch=launcher,
        boot_id="boot-1",
        outputs=plane.phase_output,
        admit=capacity,
        now=lambda: NOW,
    )


def _workflow_with_phase(plane: SqliteControlPlane) -> tuple[str, str]:
    project_id = str(uuid4())
    plane.project_config.save_draft(
        project_id, name="LP", codename="lp", config={}, create_if_absent=True
    )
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
            stop_after_phase=True,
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
    phase = PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow.id,
        phase_key=DATA,
        phase_version=1,
        position=100,
        status="pending",
        created_at=NOW,
    )
    plane.workflow.create_phases([phase])
    return workflow.id, phase.id


def _phase(phase_key: str, status: str, position: int) -> PhaseRunRow:
    return PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=str(uuid4()),
        phase_key=phase_key,
        phase_version=1,
        position=position,
        status=status,  # type: ignore[arg-type]
        created_at=NOW,
    )


def test_five_applies_run_three_and_queue_two(
    plane: SqliteControlPlane, engine: WorkflowExecutionEngine, launcher: _Launcher
) -> None:
    ids = [_workflow_with_phase(plane) for _ in range(5)]
    for workflow_id, _ in ids:
        engine.advance(workflow_id)

    assert len(launcher.started) == 3
    queued = [
        phase_id
        for _, phase_id in ids
        if plane.workflow.get_phase(phase_id).status == "pending"
    ]
    assert len(queued) == 2


def test_a_queued_phase_is_untouched_until_a_slot_frees(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    capacity: _Capacity,
) -> None:
    """The distinction that matters: a declined phase leaves no trace at all.

    A phase promoted to ``ready`` and then not launched is the "durably ready
    with no executor" state — the reconciler burns relaunch attempts on it and
    eventually fails the workflow. Queueing must not look like that.
    """

    capacity.live = capacity.limit
    workflow_id, phase_id = _workflow_with_phase(plane)

    engine.advance(workflow_id)

    phase = plane.workflow.get_phase(phase_id)
    assert phase.status == "pending"
    assert phase.relaunch_attempts == 0
    workflow = plane.workflow.get_workflow(workflow_id)
    assert workflow is not None
    assert workflow.status == "pending"
    assert launcher.started == []

    capacity.live = 0  # a worker exited
    engine.advance(workflow_id)  # what the 2 s reconciliation sweep does

    assert launcher.started == [workflow_id]
    assert plane.workflow.get_phase(phase_id).status == "ready"
    # Asked per phase: only some phases spend an apply-worker slot.
    assert set(capacity.asked) == {DATA}


def test_no_cap_configured_admits_everything(plane: SqliteControlPlane) -> None:
    """``admit=None`` must be exactly the pre-cap behaviour — every test app and
    every in-process deployment builds the engine without one."""

    started: list[str] = []
    engine = WorkflowExecutionEngine(
        workflows=plane.workflow,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        launch=lambda request: started.append(request.workflow.id),
        boot_id="boot-1",
        outputs=plane.phase_output,
        now=lambda: NOW,
    )
    for workflow_id, _ in [_workflow_with_phase(plane) for _ in range(6)]:
        engine.advance(workflow_id)
    assert len(started) == 6


def _deferrals(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if getattr(record, "event", None) == "phase_deferred"
    ]


def test_a_queued_phase_says_why_it_is_waiting(
    plane: SqliteControlPlane,
    capacity: _Capacity,
    launcher: _Launcher,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A deferral leaves no status change by design — so it must leave a
    MESSAGE, or a workflow parked on capacity is indistinguishable from a hung
    one.

    This is not hypothetical: a box whose free disk sat just below one worker's
    scratch budget (39.9 GB against 40 GB) computed capacity 0 and refused
    every promotion for hours, emitting nothing but a debug line — no warning, no
    status change, no error, and a driver polling the run forever.
    """
    engine = _engine_with(
        plane,
        capacity,
        launcher,
        lambda *_: "not enough free disk: 39.9 GB free, worker needs 40.0 GB",
    )
    capacity.live = capacity.limit
    workflow_id, phase_id = _workflow_with_phase(plane)

    with caplog.at_level(logging.WARNING, logger="ghsci.workflow.engine"):
        for _ in range(5):  # the sweep retries every couple of seconds
            engine.advance(workflow_id)

    [deferral] = _deferrals(caplog)  # announced once, not once per sweep
    assert "39.9 GB free" in deferral
    assert DATA in deferral
    # The message is the ONLY new trace: the phase must still be untouched,
    # or it lands in the "durably ready with no executor" state this avoids.
    assert plane.workflow.get_phase(phase_id).status == "pending"


def test_a_reason_provider_that_raises_still_leaves_a_message(
    plane: SqliteControlPlane,
    capacity: _Capacity,
    launcher: _Launcher,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Composing the reason reads psutil and the filesystem. If that fails, the
    deferral must still be visible — the message is a diagnostic, and a
    diagnostic that can take down the thing it describes is worse than none."""

    def boom() -> str:
        raise OSError("cannot stat scratch")

    engine = _engine_with(plane, capacity, launcher, boom)
    capacity.live = capacity.limit
    workflow_id, phase_id = _workflow_with_phase(plane)

    with caplog.at_level(logging.WARNING, logger="ghsci.workflow.engine"):
        engine.advance(workflow_id)

    [deferral] = _deferrals(caplog)
    assert "reason unavailable" in deferral
    assert plane.workflow.get_phase(phase_id).status == "pending"
    # A polling client gets the same answer, not an error.
    assert (
        engine.capacity_block_reason("p", [_phase(DATA, "pending", 100)])
        == "capacity unavailable (reason unavailable)"
    )


def _engine_with(
    plane: SqliteControlPlane,
    capacity: _Capacity,
    launcher: _Launcher,
    reason: object = None,
) -> WorkflowExecutionEngine:
    return WorkflowExecutionEngine(
        workflows=plane.workflow,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        launch=launcher,
        boot_id="boot-1",
        outputs=plane.phase_output,
        admit=capacity,
        admit_reason=reason,  # type: ignore[arg-type]
        now=lambda: NOW,
    )


def test_capacity_block_reason_is_none_while_a_worker_would_fit(
    plane: SqliteControlPlane, capacity: _Capacity, launcher: _Launcher
) -> None:
    """No block, no message. A client asks this on every poll, so answering
    with a reason when nothing is actually waiting would park a permanent
    'waiting for capacity' notice on a perfectly healthy run."""
    engine = _engine_with(plane, capacity, launcher, lambda *_: "should not be asked")

    assert engine.capacity_block_reason("p", [_phase(DATA, "pending", 100)]) is None


def test_a_phase_queued_behind_a_running_one_is_not_waiting_for_capacity(
    plane: SqliteControlPlane, capacity: _Capacity, launcher: _Launcher
) -> None:
    """Indicators running, report pending, box full: the report is waiting its
    turn, not for a slot. Asking the box anyway put "Waiting for capacity" over
    a healthy run whenever another project held the other worker slot."""
    engine = _engine_with(plane, capacity, launcher, lambda *_: "should not be asked")
    capacity.live = capacity.limit

    phases = [
        _phase(DATA, "succeeded", 100),
        _phase(INDICATORS, "running", 200),
        _phase(REPORT, "pending", 300),
    ]

    assert engine.capacity_block_reason("p", phases) is None
    assert capacity.asked == []


def test_capacity_block_reason_asks_about_the_next_phase(
    plane: SqliteControlPlane, capacity: _Capacity, launcher: _Launcher
) -> None:
    engine = _engine_with(plane, capacity, launcher, lambda *_: "full")
    capacity.live = capacity.limit

    phases = [
        _phase(DATA, "succeeded", 100),
        _phase(REPORT, "pending", 300),
        _phase(INDICATORS, "pending", 200),
    ]

    assert engine.capacity_block_reason("p", phases) == "full"
    assert capacity.asked == [INDICATORS]


def test_production_admission_never_holds_the_report_phase(tmp_path: Path) -> None:
    """The report renders in the API process and spends no worker slot, so a
    box full of other projects' workers must not queue it. Built through
    ``create_app_from_deployment`` so the check covers the wiring, not a
    stand-in."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings.deployment import DeploymentConfig

    app = create_app_from_deployment(
        DeploymentConfig.model_validate(
            {
                "executor": {"max_concurrent_applies": 1},
                "storage": {
                    "data_dir": str(tmp_path),
                    "uploads_dir": str(tmp_path / "u"),
                },
            }
        )
    )
    # Another project's apply worker holds the only slot.
    app.state.worker_supervisor._spawning = 1  # noqa: SLF001
    engine = app.state.workflow_engine

    assert engine.capacity_block_reason("p", [_phase(REPORT, "pending", 300)]) is None
    assert engine.capacity_block_reason("p", [_phase(DATA, "pending", 100)]) is not None


def test_a_deploy_draining_holds_every_next_phase_and_says_so(tmp_path: Path) -> None:
    """While the deploy's marker is up the engine starts nothing, the report
    included (it runs here, so the restart would cut it short). The phase stays
    pending; the next process starts it. Built through
    ``create_app_from_deployment`` so the check covers the wiring."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings.deployment import DeploymentConfig

    marker = tmp_path / ".apply-blocked"
    app = create_app_from_deployment(
        DeploymentConfig.model_validate(
            {
                "executor": {"admission_marker_path": str(marker)},
                "storage": {
                    "data_dir": str(tmp_path),
                    "uploads_dir": str(tmp_path / "u"),
                },
            }
        )
    )
    engine = app.state.workflow_engine
    report = [_phase(REPORT, "pending", 300)]

    assert engine.capacity_block_reason("p", report) is None
    marker.touch()
    reason = engine.capacity_block_reason("p", report)
    assert reason is not None and "update" in reason
    assert engine.capacity_block_reason("p", [_phase(DATA, "pending", 100)]) == reason
    marker.unlink()
    assert engine.capacity_block_reason("p", report) is None


def test_capacity_block_reason_without_a_provider_still_names_the_ceiling(
    plane: SqliteControlPlane, capacity: _Capacity, launcher: _Launcher
) -> None:
    """An engine built without ``admit_reason`` — every in-process deployment —
    must still say something a user can act on rather than nothing."""
    engine = _engine_with(plane, capacity, launcher, None)
    capacity.live = capacity.limit

    assert (
        engine.capacity_block_reason("p", [_phase(DATA, "pending", 100)])
        == "the apply concurrency ceiling is reached"
    )


# --- One account, one project at a time ------------------------------------


class _OneAtATime:
    """Refuses a project while another one is launching or was launched."""

    def __init__(self) -> None:
        self.launched: set[str] = set()
        self.saw: list[frozenset[str]] = []

    def __call__(
        self, _phase_key: str, project_id: str, launching: frozenset[str]
    ) -> bool:
        self.saw.append(launching)
        return not ((self.launched | launching) - {project_id})


def _engine_for(
    plane: SqliteControlPlane, admit: Any, launch: Any
) -> WorkflowExecutionEngine:
    return WorkflowExecutionEngine(
        workflows=plane.workflow,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        launch=launch,
        boot_id="boot-1",
        outputs=plane.phase_output,
        admit=admit,
        now=lambda: NOW,
    )


def test_two_projects_started_on_two_threads_do_not_both_pass(
    plane: SqliteControlPlane,
) -> None:
    """A launch is not yet a worker the supervisor counts. Admission and
    "this project is launching" are one step, so the second thread sees the
    first."""
    admit = _OneAtATime()
    started: list[str] = []
    go = threading.Barrier(2)

    def launch(request: LaunchRequest) -> None:
        started.append(request.workflow.project_id)
        admit.launched.add(request.workflow.project_id)

    engine = _engine_for(plane, admit, launch)
    ids = [_workflow_with_phase(plane)[0] for _ in range(2)]

    def run(workflow_id: str) -> None:
        go.wait(5)
        engine.advance(workflow_id)

    threads = [threading.Thread(target=run, args=(wid,)) for wid in ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert len(started) == 1


def test_a_project_is_not_counted_as_launching_after_a_failed_launch(
    plane: SqliteControlPlane,
) -> None:
    admit = _OneAtATime()

    def launch(request: LaunchRequest) -> None:
        raise RuntimeError("no worker")

    engine = _engine_for(plane, admit, launch)
    first, _ = _workflow_with_phase(plane)
    second, _ = _workflow_with_phase(plane)

    engine.advance(first)
    engine.advance(second)

    assert admit.saw[-1] == frozenset()


def test_asking_why_a_phase_waits_while_another_launches_sees_the_launch(
    plane: SqliteControlPlane,
) -> None:
    """The status route asks from a request thread while launches go on. It is
    answered from the same picture, and the lock is not held across a launch."""
    admit = _OneAtATime()
    answers: list[str | None] = []

    def launch(request: LaunchRequest) -> None:
        answers.append(
            engine.capacity_block_reason("other", [_phase(DATA, "pending", 100)])
        )

    engine = _engine_for(plane, admit, launch)
    workflow_id, _ = _workflow_with_phase(plane)
    project_id = plane.workflow.get_workflow(workflow_id).project_id  # type: ignore[union-attr]

    engine.advance(workflow_id)

    assert answers == ["the apply concurrency ceiling is reached"]
    assert admit.saw[-1] == {project_id}
    assert engine.capacity_block_reason("other", [_phase(DATA, "pending", 100)]) is None


def _production_app(tmp_path: Path) -> Any:
    from ghsci.api import create_app_from_deployment
    from ghsci.settings.deployment import DeploymentConfig

    return create_app_from_deployment(
        DeploymentConfig.model_validate(
            {
                # Room for three workers on any machine the tests run on.
                "executor": {
                    "max_concurrent_applies": 3,
                    "worker_memory_limit_bytes": 0,
                    "worker_scratch_limit_bytes": 0,
                    "host_memory_reserve_bytes": 0,
                },
                "storage": {
                    "data_dir": str(tmp_path),
                    "uploads_dir": str(tmp_path / "u"),
                },
            }
        )
    )


def _owned_project(app: Any, owner_id: str | None) -> str:
    project_id = str(uuid4())
    app.state.control_plane.project_config.save_draft(
        project_id,
        name="P",
        codename=f"p{project_id[:8]}",
        config={},
        create_if_absent=True,
        owner_id=owner_id,
    )
    return project_id


def _running(app: Any, project_id: str) -> Any:
    from ghsci.storage.ids import RunId

    return app.state.worker_supervisor.reserve(RunId(uuid4()), project_id)


def _waits(app: Any, project_id: str, phase_key: str = DATA) -> str | None:
    reason: str | None = app.state.workflow_engine.capacity_block_reason(
        project_id, [_phase(phase_key, "pending", 100)]
    )
    return reason


def test_a_second_project_of_the_same_owner_waits(tmp_path: Path) -> None:
    """One account cannot take every worker slot. Built through
    ``create_app_from_deployment`` so the check covers the wiring."""
    app = _production_app(tmp_path)
    first, second = _owned_project(app, "ann"), _owned_project(app, "ann")
    other = _owned_project(app, "bob")

    assert _waits(app, second) is None
    with _running(app, first):
        reason = _waits(app, second)
        assert reason is not None and "another of your projects" in reason
        assert _waits(app, other) is None
        # Its own next phase, and a report, are never held by it.
        assert _waits(app, first, INDICATORS) is None
        assert _waits(app, second, REPORT) is None
    assert _waits(app, second) is None


def test_projects_without_an_owner_have_no_owner_limit(tmp_path: Path) -> None:
    app = _production_app(tmp_path)
    first, second = _owned_project(app, None), _owned_project(app, None)

    with _running(app, first):
        assert _waits(app, second) is None


def test_a_running_project_being_deleted_still_counts_and_breaks_nobody(
    tmp_path: Path,
) -> None:
    """A deletion parks behind a running workflow, and hides the project from
    the ordinary read meanwhile. Its worker still counts for its owner, and
    nobody else's admission fails over it."""
    from ghsci.storage.interfaces.deletion import ProjectDeletionOperation

    app = _production_app(tmp_path)
    first, second = _owned_project(app, "ann"), _owned_project(app, "ann")
    other = _owned_project(app, "bob")
    app.state.control_plane.project_deletion.start_deletion(
        ProjectDeletionOperation(
            id=str(uuid4()),
            project_id=first,
            idempotency_key=f"project-deletion:{first}",
            requested_by=None,
            created_at=NOW,
            updated_at=NOW,
        )
    )

    with _running(app, first):
        assert _waits(app, second) is not None
        assert _waits(app, other) is None
        assert _waits(app, first) is None
