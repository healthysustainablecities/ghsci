"""Tier 3 — the workflow engine against a real control plane.

Not fakes: the engine's whole job is to be correct about *stored* state under
concurrent callers, and a fake repository would agree with whatever the engine
believed. These run against real SQLite so the claims are the real claims.

The scenario that motivates the whole design is
:func:`test_a_workflow_runs_data_preparation_then_indicators`: the browser is
not involved anywhere in it.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import DbLockedError
from ghsci.storage.interfaces.workflow import (
    PhaseOutputRow,
    PhaseRunRow,
    WorkflowRunRow,
)
from ghsci.storage.project_lease import ProjectDbBusy
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.engine import (
    PUBLISH_LOCK_POLICY,
    LaunchRequest,
    WorkflowExecutionEngine,
)
from ghsci.workflow.registry import build_default_registry

pytestmark = pytest.mark.contract

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
DATA = "data_preparation"
INDICATORS = "indicator_computation"


def _impl() -> dict[str, Any]:
    return {
        "planner": lambda **kwargs: None,
        "launcher": lambda **kwargs: None,
        "fingerprint": lambda **kwargs: "fp",
        "output_validator": lambda **kwargs: None,
    }


class _Launcher:
    """Records what it was asked to start, and can be told to fail."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.explode = False

    def __call__(self, request: LaunchRequest) -> None:
        if self.explode:
            raise RuntimeError("spawn failed")
        self.started.append(request.phase.phase_key)


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    instance = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def launcher() -> _Launcher:
    return _Launcher()


@pytest.fixture
def engine(plane: SqliteControlPlane, launcher: _Launcher) -> WorkflowExecutionEngine:
    return WorkflowExecutionEngine(
        workflows=plane.workflow,
        events=plane.workflow_event,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        launch=launcher,
        boot_id="boot-1",
        outputs=plane.phase_output,
        now=lambda: NOW,
    )


@pytest.fixture
def project(plane: SqliteControlPlane) -> str:
    pid = str(uuid4())
    plane.project_config.save_draft(
        pid, name="LP", codename="lp", config={}, create_if_absent=True
    )
    return pid


def _workflow(
    plane: SqliteControlPlane, project_id: str, *, stop_after_phase: bool = False
) -> WorkflowRunRow:
    return plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=project_id,
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase=INDICATORS,
            recompute_policy="if_changed",
            stop_after_phase=stop_after_phase,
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


def _plan(
    plane: SqliteControlPlane,
    workflow_id: str,
    keys: tuple[str, ...],
    *,
    desired: str | None = None,
) -> list[PhaseRunRow]:
    rows = [
        PhaseRunRow(
            id=str(uuid4()),
            workflow_run_id=workflow_id,
            phase_key=key,
            phase_version=1,
            position=(index + 1) * 100,
            status="pending",
            desired_input_fingerprint=desired,
            created_at=NOW,
        )
        for index, key in enumerate(keys)
    ]
    plane.workflow.create_phases(rows)
    return rows


def _status(plane: SqliteControlPlane, workflow_id: str) -> str:
    workflow = plane.workflow.get_workflow(workflow_id)
    assert workflow is not None
    return workflow.status


# --- The server-owned chain ------------------------------------------


def test_a_workflow_runs_data_preparation_then_indicators(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    """The whole point. No browser anywhere in this sequence.

    Each phase completion drives the next, from stored state alone — which is
    what makes closing the tab between them irrelevant.
    """
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA, INDICATORS))

    engine.advance(workflow.id)
    assert launcher.started == [DATA]
    assert _status(plane, workflow.id) == "running"

    plane.workflow.claim_phase_start(phases[0].id, now=NOW, fingerprint="fp")
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    engine.advance(workflow.id)
    assert launcher.started == [DATA, INDICATORS]

    plane.workflow.claim_phase_start(phases[1].id, now=NOW, fingerprint="fp")
    plane.workflow.complete_phase(phases[1].id, status="succeeded", now=NOW)
    engine.advance(workflow.id)

    assert _status(plane, workflow.id) == "succeeded"
    assert launcher.started == [DATA, INDICATORS], "no phase started twice"


def test_advance_is_idempotent(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    """Duplicate signals are the normal case, not an error case."""
    workflow = _workflow(plane, project)
    _plan(plane, workflow.id, (DATA, INDICATORS))

    engine.advance(workflow.id)
    engine.advance(workflow.id)
    engine.advance(workflow.id)

    assert launcher.started == [DATA]


def test_advance_does_nothing_while_a_phase_is_running(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA, INDICATORS))
    engine.advance(workflow.id)
    plane.workflow.claim_phase_start(phases[0].id, now=NOW, fingerprint="fp")

    engine.advance(workflow.id)

    assert launcher.started == [DATA], "indicators must wait for data preparation"


def test_a_failed_phase_fails_the_workflow_and_stops(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA, INDICATORS))
    engine.advance(workflow.id)
    plane.workflow.claim_phase_start(phases[0].id, now=NOW, fingerprint="fp")
    plane.workflow.complete_phase(
        phases[0].id, status="failed", now=NOW, error="loader exploded"
    )

    engine.advance(workflow.id)

    assert _status(plane, workflow.id) == "failed"
    assert launcher.started == [DATA], "downstream must not run after a failure"


def test_stop_after_phase_ends_a_succeeding_workflow_early(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    """Let the running phase finish and publish; do not start the next."""
    workflow = _workflow(plane, project, stop_after_phase=True)
    phases = _plan(plane, workflow.id, (DATA, INDICATORS))
    engine.advance(workflow.id)
    plane.workflow.claim_phase_start(phases[0].id, now=NOW, fingerprint="fp")
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)

    engine.advance(workflow.id)

    assert _status(plane, workflow.id) == "succeeded"
    assert launcher.started == [DATA]


def test_an_unavailable_phase_is_passed_over_not_failed(
    plane: SqliteControlPlane, launcher: _Launcher, project: str
) -> None:
    """Reports are registered but unimplemented.

    Planning one must not fail the workflow — the phase records why it could
    not run and the workflow completes on what it did.
    """
    registry = build_default_registry(data_preparation=_impl())
    engine = WorkflowExecutionEngine(
        workflows=plane.workflow,
        events=plane.workflow_event,
        registry=registry,
        launch=launcher,
        boot_id="boot-1",
        now=lambda: NOW,
    )
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA, "report_generation"))

    engine.advance(workflow.id)
    plane.workflow.claim_phase_start(phases[0].id, now=NOW, fingerprint="fp")
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    engine.advance(workflow.id)

    stored = plane.workflow.get_phase(phases[1].id)
    assert stored is not None
    assert stored.status == "unavailable"
    assert "not implemented" in (stored.error or "")
    assert _status(plane, workflow.id) == "succeeded"


# --- Launch failure ---------------------------------------------------


def test_a_launcher_that_raises_fails_the_phase_rather_than_hanging(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    """The phase is durably ready but nothing is running it.

    Left alone the workflow looks merely slow forever, which is worse than a
    failure because nothing ever surfaces it.
    """
    launcher.explode = True
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA, INDICATORS))

    engine.advance(workflow.id)

    stored = plane.workflow.get_phase(phases[0].id)
    assert stored is not None
    assert stored.status == "failed"
    assert "launch failed" in (stored.error or "")
    assert _status(plane, workflow.id) == "failed"


# --- Claims and resume ------------------------------------------------


def test_the_claim_is_released_after_a_successful_advance(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project: str,
) -> None:
    workflow = _workflow(plane, project)
    _plan(plane, workflow.id, (DATA,))
    engine.advance(workflow.id)

    # Freely claimable again, so the next completion signal can advance.
    assert plane.workflow.claim_advance(
        workflow.id, token="next", boot_id="boot-1", now=NOW
    )


def test_the_claim_is_released_even_when_advancing_raises(
    plane: SqliteControlPlane, project: str
) -> None:
    """A leaked claim is indistinguishable from one held by a dead process,
    and only a restart would clear it."""

    class _Boom:
        def __call__(self, request: LaunchRequest) -> None:
            raise KeyboardInterrupt("not caught by the launcher guard")

    engine = WorkflowExecutionEngine(
        workflows=plane.workflow,
        events=plane.workflow_event,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        launch=_Boom(),
        boot_id="boot-1",
        now=lambda: NOW,
    )
    workflow = _workflow(plane, project)
    _plan(plane, workflow.id, (DATA,))

    with pytest.raises(KeyboardInterrupt):
        engine.advance(workflow.id)

    assert plane.workflow.claim_advance(
        workflow.id, token="next", boot_id="boot-1", now=NOW
    )


def test_a_terminal_workflow_is_never_advanced(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    workflow = _workflow(plane, project)
    _plan(plane, workflow.id, (DATA,))
    plane.workflow.set_workflow_status(workflow.id, status="cancelled")

    engine.advance(workflow.id)

    assert launcher.started == []


def test_resume_advances_workflows_left_by_a_dead_process(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    """Restart recovery, end to end.

    The previous process died holding the advancement claim; without clearing
    it the workflow would be permanently unadvanceable and would look merely
    slow rather than stuck.
    """
    workflow = _workflow(plane, project)
    _plan(plane, workflow.id, (DATA, INDICATORS))
    plane.workflow.claim_advance(
        workflow.id, token="orphan", boot_id="dead-boot", now=NOW
    )

    assert engine.resume_all() == 1
    assert launcher.started == [DATA]


def test_resume_leaves_terminal_workflows_alone(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    workflow = _workflow(plane, project)
    _plan(plane, workflow.id, (DATA,))
    plane.workflow.set_workflow_status(workflow.id, status="succeeded")

    assert engine.resume_all() == 0
    assert launcher.started == []


def test_cancelling_becomes_cancelled_once_nothing_is_running(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    workflow = _workflow(plane, project)
    _plan(plane, workflow.id, (DATA, INDICATORS))
    plane.workflow.set_workflow_status(workflow.id, status="cancelling")

    engine.advance(workflow.id)

    assert _status(plane, workflow.id) == "cancelled"
    assert launcher.started == [], "cancellation must not start another phase"


# --- Events -----------------------------------------------------------


def test_advancing_records_durable_events(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project: str,
) -> None:
    """SSE reads these, so they have to exist before anyone subscribes."""
    workflow = _workflow(plane, project)
    _plan(plane, workflow.id, (DATA,))

    engine.advance(workflow.id)

    types = [e.event_type for e in plane.workflow_event.read_after(workflow.id)]
    assert "workflow_started" in types
    assert "phase_ready" in types


class _Publisher:
    """Records publications, and can be told to fail."""

    def __init__(self) -> None:
        self.published: list[str] = []
        self.explode = False
        self.lock_failures = 0
        """Consecutive transient "project is busy" failures to raise before
        succeeding — the apply subprocess still owning the project database."""
        self.lock_exc: type[Exception] = DbLockedError
        self.attempts = 0

    def __call__(self, workflow: WorkflowRunRow, phase: PhaseRunRow) -> None:
        self.attempts += 1
        if self.lock_failures > 0:
            self.lock_failures -= 1
            raise self.lock_exc("project database is busy")
        if self.explode:
            raise RuntimeError("marker write failed")
        self.published.append(phase.phase_key)


@pytest.fixture
def publisher() -> _Publisher:
    return _Publisher()


@pytest.fixture
def publishing_engine(
    plane: SqliteControlPlane, launcher: _Launcher, publisher: _Publisher
) -> WorkflowExecutionEngine:
    return WorkflowExecutionEngine(
        workflows=plane.workflow,
        events=plane.workflow_event,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        launch=launcher,
        boot_id="boot-1",
        outputs=plane.phase_output,
        publish=publisher,
        now=lambda: NOW,
    )


def test_a_succeeded_phase_is_published_before_the_next_one_starts(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    publisher: _Publisher,
    project: str,
) -> None:
    """The gap that made a live chain run produce no freshness at all.

    Data preparation succeeded, indicators started, and `project_phase_state`
    stayed empty — so the next workflow re-ran everything and invalidation
    never happened. Publication has to precede selection, because publication
    is what marks descendants stale.
    """
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA, INDICATORS))
    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)

    publishing_engine.advance(workflow.id)

    assert publisher.published == [DATA]
    assert launcher.started == [DATA, INDICATORS]


def test_a_phase_is_not_published_twice(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    publisher: _Publisher,
    project: str,
) -> None:
    """advance() is idempotent and called from five places. Publication reads
    publication_status rather than "what just happened", so repeat calls are
    free."""
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA,))
    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    plane.workflow.set_publication_status(phases[0].id, status="published")

    publishing_engine.advance(workflow.id)
    publishing_engine.advance(workflow.id)

    assert publisher.published == []


def test_a_failed_phase_is_never_published(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    publisher: _Publisher,
    project: str,
) -> None:
    """Publication is what makes an output current and its descendants stale.
    A failed rerun must leave the previous generation current."""
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA,))
    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(
        phases[0].id, status="failed", now=NOW, error="loader exploded"
    )

    publishing_engine.advance(workflow.id)

    assert publisher.published == []
    assert _status(plane, workflow.id) == "failed"


def test_a_failed_publication_fails_the_workflow_but_keeps_the_phase(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    publisher: _Publisher,
    project: str,
) -> None:
    """Publication is what makes a phase's work usable.

    Nothing published means no output row, no current pointer and no
    invalidation — so calling the workflow succeeded would claim the one thing
    the caller asked for and did not get. The phase keeps its succeeded status
    and its tasks; only the workflow reports the failure, and the next run
    re-runs the phase because nothing was ever made current.

    Reported rather than retried on purpose: a terminal workflow never calls
    advance() again, so a retry that only fires while it is alive is not one.
    """
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA,))
    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    publisher.explode = True

    publishing_engine.advance(workflow.id)

    assert _status(plane, workflow.id) == "failed"
    stored = plane.workflow.get_phase(phases[0].id)
    assert stored is not None
    assert stored.status == "succeeded", "its tasks really did succeed"
    assert stored.publication_status == "failed"


def test_a_marker_committed_failure_defers_to_the_reconciler(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    publisher: _Publisher,
    project: str,
) -> None:
    """The project database holds the output; only the control-plane half is
    missing. That gap is recoverable, so the workflow must stay open for the
    reconciler instead of failing — and must not finish, because downstream
    would be selected against the previous generation."""
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA,))
    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)

    def marker_then_crash(wf: WorkflowRunRow, phase: PhaseRunRow) -> None:
        plane.workflow.set_publication_status(phase.id, status="marker_committed")
        raise RuntimeError("control plane write failed")

    publishing_engine._publish = marker_then_crash  # noqa: SLF001

    publishing_engine.advance(workflow.id)

    assert _status(plane, workflow.id) == "running"
    stored = plane.workflow.get_phase(phases[0].id)
    assert stored is not None
    assert stored.publication_status == "marker_committed"


def test_a_pending_failure_fails_the_workflow_not_the_reconciler(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    publisher: _Publisher,
    project: str,
) -> None:
    """pending means the marker itself never committed. Nothing was published
    and nothing is recoverable; deferring would hand a deterministic failure
    to the 2-second reconcile loop with no exit."""
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA,))
    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)

    def pending_then_crash(wf: WorkflowRunRow, phase: PhaseRunRow) -> None:
        plane.workflow.set_publication_status(phase.id, status="pending")
        raise RuntimeError("marker write failed")

    publishing_engine._publish = pending_then_crash  # noqa: SLF001

    publishing_engine.advance(workflow.id)

    assert _status(plane, workflow.id) == "failed"
    stored = plane.workflow.get_phase(phases[0].id)
    assert stored is not None
    assert stored.publication_status == "failed"


def test_an_abandoned_publication_fails_the_workflow_without_retrying(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    publisher: _Publisher,
    project: str,
) -> None:
    """Once the reconciler has abandoned a publication as failed, advance must
    close the workflow — republishing here would reopen the loop the durable
    attempt bound exists to end."""
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA,))
    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    plane.workflow.set_publication_status(phases[0].id, status="failed")

    publishing_engine.advance(workflow.id)

    assert publisher.published == [], "a failed publication is never retried"
    assert _status(plane, workflow.id) == "failed"


def test_a_phase_succeeding_as_cancel_lands_still_publishes(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    publisher: _Publisher,
    project: str,
) -> None:
    """Cancel racing a success must not drop the output.

    The phase's work is complete and its output is real; finishing the
    workflow cancelled *before* publishing would leave publication_status at
    not_required — a state the reconciler never revisits — and descendants
    would keep reading the previous generation as current forever.
    """
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA, INDICATORS))
    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    plane.workflow.set_workflow_status(workflow.id, status="cancelling")

    publishing_engine.advance(workflow.id)

    assert publisher.published == [DATA], "the finished output is published"
    assert _status(plane, workflow.id) == "cancelled"


# --- Publication vs the project database's writer lock -------------------
#
# `advance_on_terminal=not use_worker` already defers publication until the
# supervisor sees the apply subprocess exit, but `advance` has five callers and
# one can arrive in the gap between the worker reporting terminal and the OS
# releasing the file. A real Reykjavik run lost 36 minutes of SUCCESSFUL data
# preparation to that gap: the phase succeeded, publication hit the lock, and
# the engine's fail-fast branch — correct for deterministic failures — turned a
# transient race into a failed workflow.


@pytest.fixture(autouse=True)
def _no_publish_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the retry logic, drop the wall clock.

    A zero initial delay makes every computed delay zero, and the jitter draw is
    skipped for a zero delay — so the attempt sequence is exercised exactly as in
    production while the suite never sleeps.
    """
    monkeypatch.setattr(
        "ghsci.workflow.engine.PUBLISH_LOCK_POLICY",
        replace(PUBLISH_LOCK_POLICY, initial_delay_seconds=0.0),
    )


@pytest.mark.parametrize("busy_exc", [DbLockedError, ProjectDbBusy])
def test_a_transient_project_lock_does_not_lose_a_succeeded_phase(
    busy_exc: type[Exception],
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    publisher: _Publisher,
    project: str,
) -> None:
    """The Reykjavik and Ljubljana regressions. The same transient condition
    surfaces as ``DbLockedError`` from DuckDB's file lock and as ``ProjectDbBusy``
    from the lease gate that fires before DuckDB is opened — publication waits out
    both. Catching only the first is what let Ljubljana fail after a successful
    119 s data preparation."""
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA,))
    publisher.lock_exc = busy_exc
    publisher.lock_failures = 2

    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    publishing_engine.advance(workflow.id)

    assert publisher.published == [DATA]
    assert publisher.attempts == 3
    assert plane.workflow.get_workflow(workflow.id).status == "succeeded"


def test_a_lock_that_never_clears_still_fails(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    publisher: _Publisher,
    project: str,
) -> None:
    """Bounded on purpose: a lock outliving the retries is an orphaned worker,
    which is a real failure and must be reported as one rather than spun on."""
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA,))
    publisher.lock_failures = 999

    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    publishing_engine.advance(workflow.id)

    assert publisher.published == []
    assert publisher.attempts == PUBLISH_LOCK_POLICY.max_attempts
    assert plane.workflow.get_workflow(workflow.id).status == "failed"


def test_a_non_lock_publication_failure_is_not_retried(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    publisher: _Publisher,
    project: str,
) -> None:
    """The narrowness is the point. Every other exception keeps the original
    fail-fast behaviour, because for those the caller's deterministic-failure
    assumption still holds."""
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA,))
    publisher.explode = True

    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    publishing_engine.advance(workflow.id)

    assert publisher.attempts == 1
    assert plane.workflow.get_workflow(workflow.id).status == "failed"


# --- A phase that writes in place and then fails ------------------------


def _publish_data(plane: SqliteControlPlane, project_id: str, fingerprint: str) -> None:
    """A published, current data-preparation output at ``fingerprint``."""
    workflow = _workflow(plane, project_id)
    (phase,) = _plan(plane, workflow.id, (DATA,))
    plane.phase_output.publish(
        PhaseOutputRow(
            id=str(uuid4()),
            project_id=project_id,
            scenario_id=None,
            scenario_key="",
            phase_key=DATA,
            phase_version=1,
            generation=1,
            phase_run_id=phase.id,
            input_fingerprint=fingerprint,
            created_at=NOW,
        ),
        invalidates=[],
        now=NOW,
    )
    plane.workflow.set_workflow_status(workflow.id, status="succeeded")


def _data_prep_run(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project_id: str,
    *,
    desired: str,
    outcome: str,
) -> None:
    """Run data preparation at ``desired`` to ``outcome`` (failed / cancelled)."""
    workflow = _workflow(plane, project_id)
    (phase, _) = _plan(plane, workflow.id, (DATA, INDICATORS), desired=desired)
    engine.advance(workflow.id)
    plane.workflow.claim_phase_start(phase.id, now=NOW, fingerprint=desired)
    if outcome == "cancelled":
        plane.workflow.set_workflow_status(workflow.id, status="cancelling")
    plane.workflow.complete_phase(phase.id, status=outcome, now=NOW, error="boom")
    engine.advance(workflow.id)


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
def test_a_changed_input_apply_that_stops_midway_stops_vouching_for_the_old_output(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project: str,
    outcome: str,
) -> None:
    """Loaders commit one by one. A run on CHANGED inputs that dies after the
    first of them has already rewritten the canonical store, so the output
    published for the OLD inputs no longer describes it. Left current, reverting
    the draft made the old fingerprint match again and data preparation was
    skipped — indicators then computed on a store that is part new, part old,
    and were published as if it were the old one."""
    _publish_data(plane, project, "fp-A")

    _data_prep_run(plane, engine, project, desired="fp-B", outcome=outcome)

    state = plane.phase_output.get_current(project, "", DATA)
    assert state is not None
    assert state.stale_since is not None
    assert state.invalidation_reason == "partial_apply"


def test_a_same_input_refresh_that_fails_keeps_the_output_current(
    plane: SqliteControlPlane, engine: WorkflowExecutionEngine, project: str
) -> None:
    """The inputs did not change, so what a half-finished refresh rewrote is the
    same data again; the published output still describes the store."""
    _publish_data(plane, project, "fp-A")

    _data_prep_run(plane, engine, project, desired="fp-A", outcome="failed")

    state = plane.phase_output.get_current(project, "", DATA)
    assert state is not None and state.stale_since is None


def test_a_failed_first_run_has_nothing_to_invalidate(
    plane: SqliteControlPlane, engine: WorkflowExecutionEngine, project: str
) -> None:
    _data_prep_run(plane, engine, project, desired="fp-B", outcome="failed")

    assert plane.phase_output.get_current(project, "", DATA) is None


def test_a_failed_indicator_run_leaves_data_preparation_current(
    plane: SqliteControlPlane, engine: WorkflowExecutionEngine, project: str
) -> None:
    """Indicators write versioned result sets, not the canonical store in place:
    only a phase that rewrites shared state can leave it undescribed."""
    _publish_data(plane, project, "fp-A")
    workflow = _workflow(plane, project)
    data, indicators = _plan(plane, workflow.id, (DATA, INDICATORS), desired="fp-B")
    plane.workflow.complete_phase(data.id, status="skipped", now=NOW)
    engine.advance(workflow.id)
    plane.workflow.claim_phase_start(indicators.id, now=NOW, fingerprint="fp-B")
    plane.workflow.complete_phase(indicators.id, status="failed", now=NOW, error="boom")

    engine.advance(workflow.id)

    state = plane.phase_output.get_current(project, "", DATA)
    assert state is not None and state.stale_since is None
