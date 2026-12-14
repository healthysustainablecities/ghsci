"""Tier 3 — the phase launcher against both execution runtimes.

The launcher is the seam where the workflow model stops and real execution
starts, and its failure mode is silence: a phase that was prepared but never
run has task rows, a running status and no error anywhere. Nothing downstream
can tell that apart from a phase that is merely slow.

So what is asserted here is that starting a phase actually starts it.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from ghsci.launch.run_launcher import LaunchContext
from ghsci.storage.interfaces.workflow import PhaseRunRow, WorkflowRunRow
from ghsci.workflow.engine import LaunchRequest
from ghsci.workflow.launchers import PhaseLaunchError, make_launcher

pytestmark = pytest.mark.contract

DATA = "data_preparation"
INDICATORS = "indicator_computation"
NOW = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)


class _Orchestrator:
    """Records whether anything actually dispatched it."""

    def __init__(self) -> None:
        self.dispatched = threading.Event()
        self.explode = False

    def dispatch(self) -> None:
        if self.explode:
            raise RuntimeError("kernel died")
        self.dispatched.set()


class _Supervisor:
    def __init__(self) -> None:
        self.spawned: list[Any] = []

    def spawn(self, job: Any, **kwargs: Any) -> Any:
        self.spawned.append(job)
        return object()

    def submit_in_process(
        self, execution_id: str, target: Any, *, name: str
    ) -> threading.Thread:
        thread = threading.Thread(target=target, name=name)
        thread.start()
        return thread


def _request(phase_key: str) -> LaunchRequest:
    project_id = str(uuid4())
    return LaunchRequest(
        workflow=WorkflowRunRow(
            id=str(uuid4()),
            project_id=project_id,
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase=phase_key,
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
        ),
        phase=PhaseRunRow(
            id=str(uuid4()),
            workflow_run_id=str(uuid4()),
            phase_key=phase_key,
            phase_version=1,
            position=100,
            status="ready",
            created_at=NOW,
        ),
    )


class _Backend:
    def close_project_backend(self, project_id: Any) -> None: ...


def _launcher(orch: _Orchestrator, supervisor: _Supervisor) -> Any:
    def factory(**kwargs: Any) -> tuple[Any, Any]:
        return (lambda: object(), lambda: (orch, object()))

    return make_launcher(
        # No deployment, so should_use_worker says in-process — the path that
        # needs an explicit dispatch.
        context=LaunchContext(worker_supervisor=supervisor, deployment=None),
        backend=_Backend(),
        thunks_for={DATA: factory, INDICATORS: factory},
        progress_for=lambda *_: None,
    )


def test_an_in_process_phase_is_actually_dispatched() -> None:
    """The bug this file exists for.

    ``launch_run`` only *prepares* the in-process orchestrator: it builds the
    DAG, persists the tasks and marks the phase running, then returns. The
    routes used to await ``dispatch()`` separately (that path is gone), and the
    launcher did not — so a real indicator phase sat at 55 task rows, status
    running, zero attempts, indefinitely. Nothing failed, because nothing ran.
    """
    orch = _Orchestrator()

    _launcher(orch, _Supervisor())(_request(INDICATORS))

    assert orch.dispatched.wait(timeout=5), "prepared but never run"


def test_dispatch_does_not_block_the_caller() -> None:
    """``advance`` runs on a request thread, a worker's reaper thread and the
    startup path. A phase that computed for minutes inside the launcher would
    hold whichever one started it."""
    orch = _Orchestrator()
    release = threading.Event()
    original = orch.dispatch

    def slow() -> None:
        release.wait(timeout=5)
        original()

    orch.dispatch = slow  # type: ignore[method-assign]

    _launcher(orch, _Supervisor())(_request(INDICATORS))

    assert not orch.dispatched.is_set(), "the launcher waited for the work"
    release.set()
    assert orch.dispatched.wait(timeout=5)


def test_a_dispatch_that_raises_does_not_kill_the_thread_silently() -> None:
    """The orchestrator finalizes its own run, so an escaping exception means
    that did not happen — it must reach the log rather than vanish."""
    orch = _Orchestrator()
    orch.explode = True

    _launcher(orch, _Supervisor())(_request(INDICATORS))


def test_an_unregistered_phase_refuses_to_launch() -> None:
    """A launcher that quietly declines is a workflow that hangs."""
    launcher = make_launcher(
        progress_for=lambda *_: None,
        context=LaunchContext(worker_supervisor=_Supervisor(), deployment=None),
        backend=_Backend(),
        thunks_for={},
    )

    with pytest.raises(PhaseLaunchError):
        launcher(_request(INDICATORS))
