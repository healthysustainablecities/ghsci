"""Tier 3 — the workflow engine against a real control plane.

Not fakes: the engine's whole job is to be correct about *stored* state under
concurrent callers, and a fake repository would agree with whatever the engine
believed. These run against real SQLite so the claims are the real claims.

The scenario that motivates the whole design is
:func:`test_a_workflow_runs_data_preparation_then_indicators`: the browser is
not involved anywhere in it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.domain import SourceUpdateMode
from ghsci.launch.fingerprints import AnalysisFingerprints
from ghsci.orchestration.worker_runner import ExecutionStoppingError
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
from ghsci.workflow.freshness import phase_states
from ghsci.workflow.registry import build_default_registry
from ghsci.workflow.scope import derive_freshness, select_phases

pytestmark = pytest.mark.contract

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
DATA = "data_preparation"
INDICATORS = "indicator_computation"


def _impl() -> dict[str, Any]:
    return {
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


def _engine(plane: SqliteControlPlane, launcher: _Launcher) -> WorkflowExecutionEngine:
    return WorkflowExecutionEngine(
        workflows=plane.workflow,
        registry=build_default_registry(
            data_preparation=_impl(), indicator_computation=_impl()
        ),
        launch=launcher,
        boot_id="boot-1",
        outputs=plane.phase_output,
        now=lambda: NOW,
    )


@pytest.fixture
def engine(
    plane: SqliteControlPlane, launcher: _Launcher, release: Callable[[str], None]
) -> WorkflowExecutionEngine:
    release("v1")
    return _engine(plane, launcher)


@pytest.fixture
def project(plane: SqliteControlPlane) -> str:
    pid = str(uuid4())
    plane.project_config.save_draft(
        pid, name="LP", codename="lp", config={}, create_if_absent=True
    )
    return pid


def _workflow(
    plane: SqliteControlPlane,
    project_id: str,
    *,
    stop_after_phase: bool = False,
    source_update_mode: SourceUpdateMode = "use_available",
    code_version: str = "v1",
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
            source_update_mode=source_update_mode,
            stop_after_phase=stop_after_phase,
            status="pending",
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="tester",
            code_version=code_version,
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
    started = plane.workflow.get_workflow(workflow.id)
    assert started is not None
    assert (started.status, started.started_at) == ("running", NOW)
    ready = plane.workflow.get_phase(phases[0].id)
    assert ready is not None and ready.status == "ready"

    plane.workflow.claim_phase_start(phases[0].id, now=NOW, fingerprint="fp")
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    engine.advance(workflow.id)
    assert launcher.started == [DATA, INDICATORS]

    plane.workflow.claim_phase_start(phases[1].id, now=NOW, fingerprint="fp")
    plane.workflow.complete_phase(phases[1].id, status="succeeded", now=NOW)
    engine.advance(workflow.id)

    assert _status(plane, workflow.id) == "succeeded"
    assert launcher.started == [DATA, INDICATORS], "no phase started twice"


def test_advance_does_nothing_while_a_phase_is_running(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    project: str,
) -> None:
    """Duplicate signals are the normal case, whether the phase is still
    ``ready`` or already ``running``."""
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA, INDICATORS))
    engine.advance(workflow.id)
    engine.advance(workflow.id)
    assert launcher.started == [DATA], "a ready phase is launched once"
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


def test_a_phase_the_stopping_api_could_not_start_waits_for_the_next_one(
    plane: SqliteControlPlane, project: str
) -> None:
    """Nothing went wrong with the run: the API was stopped as its turn came."""

    def refuse(_request: LaunchRequest) -> None:
        raise ExecutionStoppingError("execution supervisor is shutting down")

    engine = WorkflowExecutionEngine(
        workflows=plane.workflow,
        registry=build_default_registry(data_preparation=_impl()),
        launch=refuse,
        boot_id="boot-1",
    )
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA, INDICATORS))

    engine.advance(workflow.id)

    stored = plane.workflow.get_phase(phases[0].id)
    assert stored is not None
    assert (stored.status, stored.error) == ("ready", None)
    assert _status(plane, workflow.id) != "failed"
    assert plane.workflow.reset_phase_for_resume(stored.id)


# --- Claims and resume ------------------------------------------------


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


# --- Durable state ----------------------------------------------------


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
    assert publisher.attempts == 1, "only a busy project database is retried"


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


def test_a_cancel_during_publication_stops_the_next_phase(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    launcher: _Launcher,
    monkeypatch: pytest.MonkeyPatch,
    project: str,
) -> None:
    """Publishing can wait minutes for the project database. A cancel accepted in
    that time was overwritten by the start of the next phase, which nothing had
    signalled: the run went on to the end."""
    workflow = _workflow(plane, project)
    phases = _plan(plane, workflow.id, (DATA, INDICATORS))
    publishing_engine.advance(workflow.id)
    plane.workflow.complete_phase(phases[0].id, status="succeeded", now=NOW)
    publish = publishing_engine._publish  # noqa: SLF001
    assert publish is not None

    def cancelled_meanwhile(workflow: WorkflowRunRow, phase: PhaseRunRow) -> None:
        publish(workflow, phase)
        assert plane.workflow.request_cancel(workflow.id)

    monkeypatch.setattr(publishing_engine, "_publish", cancelled_meanwhile)

    publishing_engine.advance(workflow.id)

    assert launcher.started == [DATA]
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


# --- A phase that writes in place and then fails ------------------------


def _publish_output(
    plane: SqliteControlPlane,
    project_id: str,
    fingerprint: str,
    *,
    phase_key: str = DATA,
) -> None:
    """A published, current output of ``phase_key`` at ``fingerprint``."""
    workflow = _workflow(plane, project_id)
    (phase,) = _plan(plane, workflow.id, (phase_key,))
    plane.phase_output.publish(
        PhaseOutputRow(
            id=str(uuid4()),
            project_id=project_id,
            scenario_id=None,
            scenario_key="",
            phase_key=phase_key,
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
    source_update_mode: SourceUpdateMode = "use_available",
    started: bool = True,
    descendants_stale: str | None = None,
    code_version: str = "v1",
) -> None:
    """Run data preparation at ``desired`` to ``outcome`` (failed / cancelled).

    ``started=False`` is a run whose executor never claimed the phase.
    ``descendants_stale`` is the reason the command service stamps on the
    indicators when it admits the run."""
    workflow = _workflow(
        plane,
        project_id,
        source_update_mode=source_update_mode,
        code_version=code_version,
    )
    (phase, _) = _plan(plane, workflow.id, (DATA, INDICATORS), desired=desired)
    if descendants_stale is not None:
        plane.phase_output.invalidate_current(
            project_id,
            "",
            INDICATORS,
            now=NOW,
            reason=descendants_stale,
            workflow_run_id=(
                workflow.id if descendants_stale == "upstream_refresh_pending" else None
            ),
        )
    engine.advance(workflow.id)
    if started:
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
    _publish_output(plane, project, "fp-A")

    _data_prep_run(plane, engine, project, desired="fp-B", outcome=outcome)

    state = plane.phase_output.get_current(project, "", DATA)
    assert state is not None
    assert state.stale_since is not None
    assert state.invalidation_reason == "partial_apply"


def test_a_same_input_rerun_that_fails_keeps_the_output_current(
    plane: SqliteControlPlane, engine: WorkflowExecutionEngine, project: str
) -> None:
    """The inputs did not change and the sources are the pinned ones, so what a
    half-finished rerun rewrote is the same data again; the published output
    still describes the store."""
    _publish_output(plane, project, "fp-A")

    _data_prep_run(plane, engine, project, desired="fp-A", outcome="failed")

    state = plane.phase_output.get_current(project, "", DATA)
    assert state is not None and state.stale_since is None


@pytest.mark.parametrize(
    ("created_by", "finished_by", "started", "stale"),
    [
        ("v2", "v2", True, True),
        # Created before the update and taken up again after the restart.
        ("v1", "v2", True, True),
        # Worked by an update that was then rolled back.
        ("v2", "v1", True, True),
        ("v2", "v2", False, False),
    ],
)
def test_a_same_input_rerun_by_other_code_that_stops_stops_vouching(
    plane: SqliteControlPlane,
    launcher: _Launcher,
    release: Callable[[str], None],
    project: str,
    created_by: str,
    finished_by: str,
    started: bool,
    stale: bool,
) -> None:
    """Other code may write other data from the same inputs, so a run that started
    may have left the store part one, part the other."""
    _publish_output(plane, project, "fp-A")
    release(finished_by)

    _data_prep_run(
        plane,
        _engine(plane, launcher),
        project,
        desired="fp-A",
        outcome="cancelled",
        started=started,
        code_version=created_by,
    )

    state = plane.phase_output.get_current(project, "", DATA)
    assert state is not None
    assert state.invalidation_reason == ("partial_apply" if stale else None)


@pytest.mark.parametrize("mode", ["check_for_updates", "force_redownload"])
@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
def test_a_source_refresh_that_stops_midway_stops_vouching_for_the_output(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project: str,
    mode: SourceUpdateMode,
    outcome: str,
) -> None:
    """The fingerprint is the settings, and a refresh re-reads upstreams that may
    have moved under unchanged settings: a loader that committed before the stop
    put new data into a store the published output was built from. Same inputs
    no longer mean same data."""
    _publish_output(plane, project, "fp-A")

    _data_prep_run(
        plane, engine, project, desired="fp-A", outcome=outcome, source_update_mode=mode
    )

    state = plane.phase_output.get_current(project, "", DATA)
    assert state is not None
    assert state.stale_since is not None
    assert state.invalidation_reason == "partial_apply"


def test_a_source_refresh_whose_publication_is_abandoned_stops_vouching_too(
    plane: SqliteControlPlane,
    publishing_engine: WorkflowExecutionEngine,
    project: str,
) -> None:
    """Every loader committed and the phase succeeded, but nothing published:
    the store is fully refreshed and the pointer still describes the old one."""
    _publish_output(plane, project, "fp-A")
    workflow = _workflow(plane, project, source_update_mode="check_for_updates")
    (phase, _) = _plan(plane, workflow.id, (DATA, INDICATORS), desired="fp-A")
    publishing_engine.advance(workflow.id)
    plane.workflow.claim_phase_start(phase.id, now=NOW, fingerprint="fp-A")
    plane.workflow.complete_phase(phase.id, status="succeeded", now=NOW)
    plane.workflow.set_publication_status(phase.id, status="failed")

    publishing_engine.advance(workflow.id)

    state = plane.phase_output.get_current(project, "", DATA)
    assert state is not None
    assert state.invalidation_reason == "partial_apply"


def test_a_source_refresh_that_never_started_keeps_the_output_current(
    plane: SqliteControlPlane, engine: WorkflowExecutionEngine, project: str
) -> None:
    """No loader ran, so none rewrote anything: a refresh that could not get an
    executor costs the user nothing they had."""
    _publish_output(plane, project, "fp-A")

    _data_prep_run(
        plane,
        engine,
        project,
        desired="fp-A",
        outcome="failed",
        source_update_mode="check_for_updates",
        started=False,
    )

    state = plane.phase_output.get_current(project, "", DATA)
    assert state is not None and state.stale_since is None


@pytest.mark.parametrize(
    "reason", ["upstream_refresh_pending", "upstream_source_changed"]
)
@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
def test_after_a_stopped_refresh_the_next_default_run_starts_at_data_preparation(
    plane: SqliteControlPlane,
    engine: WorkflowExecutionEngine,
    project: str,
    reason: str,
    outcome: str,
) -> None:
    """Planning trusts the pointer. With data preparation left current, a default
    run found only the indicators stale (or nothing at all, once the failed run
    restored them) and the indicators were recomputed over a store the refresh
    had half rewritten, then published as current."""
    _publish_output(plane, project, "fp-A")
    _publish_output(plane, project, "fp-I", phase_key=INDICATORS)

    _data_prep_run(
        plane,
        engine,
        project,
        desired="fp-A",
        outcome=outcome,
        source_update_mode="check_for_updates",
        descendants_stale=reason,
    )

    registry = build_default_registry(
        data_preparation=_impl(), indicator_computation=_impl()
    )
    freshness = derive_freshness(
        registry,
        phase_states(
            registry=registry,
            outputs=plane.phase_output,
            project_id=project,
            scenario_key="",
            desired=AnalysisFingerprints(map_layers="fp-A", indicators="fp-I"),
            lifecycle=None,
        ),
    )
    plan = select_phases(
        registry, scope="required", target_phase=INDICATORS, freshness=freshness
    )
    assert plan[:1] == (DATA,)


def test_an_indicator_run_that_dies_stops_vouching_for_its_own_output_only(
    plane: SqliteControlPlane, engine: WorkflowExecutionEngine, project: str
) -> None:
    """Results go live before the phase ends. A run on other inputs that dies in
    between leaves its results on show under the output of the run before it;
    with the settings changed back, that output read as current."""
    _publish_output(plane, project, "fp-A")
    _publish_output(plane, project, "fp-A", phase_key=INDICATORS)
    workflow = _workflow(plane, project)
    data, indicators = _plan(plane, workflow.id, (DATA, INDICATORS), desired="fp-B")
    plane.workflow.complete_phase(data.id, status="skipped", now=NOW)
    engine.advance(workflow.id)
    plane.workflow.claim_phase_start(indicators.id, now=NOW, fingerprint="fp-B")
    plane.workflow.complete_phase(indicators.id, status="failed", now=NOW, error="boom")

    engine.advance(workflow.id)

    state = plane.phase_output.get_current(project, "", DATA)
    assert state is not None and state.stale_since is None
    results = plane.phase_output.get_current(project, "", INDICATORS)
    assert results is not None
    assert results.invalidation_reason == "partial_apply"
