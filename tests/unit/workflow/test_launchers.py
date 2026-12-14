"""Tier 2 — phase launchers.

A launcher's contract is narrow and its failure modes are not: it either starts
one phase and returns, or it raises so the engine can fail the phase. What it
must never do is quietly decline, which leaves a phase durably ready with
nothing running it and a workflow that looks merely slow.

These drive the seam with fake thunks. The real ``launch_run`` is exercised by
the subprocess integration tests; what is pinned here is that the launcher uses
it rather than growing a second launch path beside it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from ghsci.launch.run_launcher import LaunchContext
from ghsci.storage.interfaces.workflow import PhaseRunRow, WorkflowRunRow
from ghsci.workflow.engine import LaunchRequest
from ghsci.workflow.launchers import PhaseLaunchError, make_launcher

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
DATA = "data_preparation"


def _workflow(project_id: str) -> WorkflowRunRow:
    return WorkflowRunRow(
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
        workflow_definition_json={},
        workflow_definition_hash="h",
        idempotency_key=None,
        request_fingerprint=None,
        created_by="tester",
        code_version="v1",
        trace_context=None,
        created_at=NOW,
    )


def _phase(workflow_id: str, key: str = DATA) -> PhaseRunRow:
    return PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow_id,
        phase_key=key,
        phase_version=1,
        position=100,
        status="ready",
        created_at=NOW,
    )


def _request(key: str = DATA) -> LaunchRequest:
    workflow = _workflow(str(uuid4()))
    return LaunchRequest(workflow=workflow, phase=_phase(workflow.id, key))


def test_an_unregistered_phase_raises_rather_than_declining(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A launcher that quietly does nothing is a workflow that hangs.

    The engine turns this into a failed phase with a reason; silence would
    leave it ready forever with nothing running it.
    """
    launch = make_launcher(
        progress_for=lambda *_: None,
        context=LaunchContext(worker_supervisor=None),
        backend=object(),
        thunks_for={},
    )

    with pytest.raises(PhaseLaunchError, match="no launcher registered"):
        launch(_request("report_generation"))


def test_the_registered_factory_receives_the_workflow_and_phase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The factory needs both: the phase says what to run, the workflow says
    which project and against which pinned configuration."""
    seen: dict[str, Any] = {}

    def factory(**kwargs: Any) -> tuple[Any, Any]:
        seen.update(kwargs)
        return (lambda: None, lambda: (None, None))

    import ghsci.launch.run_launcher as run_launcher
    import ghsci.workflow.launchers as launchers

    monkeypatch.setattr(launchers, "resolve_paths", lambda *a, **k: "paths")
    monkeypatch.setattr(launchers, "should_use_worker", lambda *a, **k: False)
    monkeypatch.setattr(run_launcher, "launch_run", lambda **kwargs: (None, None, None))

    request = _request()
    launch = make_launcher(
        progress_for=lambda *_: None,
        context=LaunchContext(worker_supervisor=None),
        backend=object(),
        thunks_for={DATA: factory},
    )
    launch(request)

    assert seen["workflow"] is request.workflow
    assert seen["phase"] is request.phase
    assert seen["paths"] == "paths"


def test_the_launcher_delegates_to_the_shared_launch_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not a second launch path.

    The shared one marks an owned run failed on a spawn failure and cleans up
    staged files; a parallel implementation that forgot either would leave a
    wedged run and orphaned uploads.
    """
    calls: list[dict[str, Any]] = []

    import ghsci.launch.run_launcher as run_launcher
    import ghsci.workflow.launchers as launchers

    monkeypatch.setattr(launchers, "resolve_paths", lambda *a, **k: "paths")
    monkeypatch.setattr(launchers, "should_use_worker", lambda *a, **k: True)
    monkeypatch.setattr(
        run_launcher,
        "launch_run",
        lambda **kwargs: (calls.append(kwargs), (None, "handle", None))[1],
    )

    launch = make_launcher(
        progress_for=lambda *_: None,
        context=LaunchContext(worker_supervisor="supervisor"),
        backend="backend",
        thunks_for={DATA: lambda **k: (lambda: "job", lambda: ("orch", "row"))},
    )
    launch(_request())

    assert len(calls) == 1
    assert calls[0]["backend"] == "backend"
    assert calls[0]["use_worker"] is True
    assert calls[0]["build_job"]() == "job"


def test_launch_binds_resolved_owner_not_request_actor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ghsci.launch.run_launcher as run_launcher
    import ghsci.workflow.launchers as launchers
    from ghsci.principal import acting_as, current_principal

    owner, actor = str(uuid4()), str(uuid4())
    observed = []
    monkeypatch.setattr(launchers, "resolve_paths", lambda *a, **k: "paths")
    monkeypatch.setattr(launchers, "should_use_worker", lambda *a, **k: True)

    def start(**kwargs: Any) -> Any:
        observed.append(kwargs["build_job"]())
        return None, "worker", None

    monkeypatch.setattr(run_launcher, "launch_run", start)
    launch = make_launcher(
        progress_for=lambda *_: None,
        context=LaunchContext(worker_supervisor=None),
        backend=object(),
        principal_for=lambda pid: owner,
        thunks_for={DATA: lambda **kwargs: (current_principal, lambda: (None, None))},
    )
    with acting_as(actor):
        launch(_request())
        assert current_principal() == actor
    assert observed == [owner]


def test_the_worker_decision_comes_from_the_phase_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Data preparation is crash-isolated in a subprocess; indicator
    computation runs in-process on the shared connection."""
    asked: list[str] = []

    import ghsci.launch.run_launcher as run_launcher
    import ghsci.workflow.launchers as launchers

    monkeypatch.setattr(launchers, "resolve_paths", lambda *a, **k: "paths")
    monkeypatch.setattr(
        launchers,
        "should_use_worker",
        lambda deployment, *, run_kind: asked.append(run_kind) or False,
    )
    monkeypatch.setattr(run_launcher, "launch_run", lambda **kwargs: (None, None, None))

    launch = make_launcher(
        progress_for=lambda *_: None,
        context=LaunchContext(worker_supervisor=None),
        backend=object(),
        thunks_for={DATA: lambda **k: (lambda: None, lambda: (None, None))},
    )
    launch(_request())

    assert asked == [DATA]
