"""Tier 5 — a workflow always settles, whatever goes wrong inside it.

The retired apply suite had a large cluster of "does not strand" regressions,
each pinning the same invariant against a different failure point: whatever
raises, the durable execution record must reach a terminal state before the
exception escapes. A stranded record was not merely untidy — the in-flight
guard treated it as active, so the project was blocked until a restart's
reconciliation pass cleared it.

The invariant survives the workflow migration unchanged; what changed is the
record. A phase run is the execution record now, and one workflow per project is
the guard. So each case here breaks something at a different depth and asserts
the same thing: the workflow ends terminal, and the project can be run again.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import UnknownProjectError
from tests.e2e.conftest import (
    phase_of,
    run_workflow,
    seed_draft,
    start_workflow,
    workflow_config,
)

pytestmark = pytest.mark.e2e

_DATA_PREP = {
    "scope": "phase_only",
    "start_phase": "data_preparation",
    "target_phase": "data_preparation",
}


def _can_run_again(client: TestClient, pid: str) -> bool:
    """Whether the project accepts new work — i.e. nothing is stranded active."""
    status, _ = start_workflow(client, pid, **_DATA_PREP)
    return status in (200, 202)


def test_a_loader_failure_settles_the_workflow_and_frees_the_project(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain_failing: Any
) -> None:
    """The ordinary failure. The phase carries the reason, and — the part that
    used to break — the project is immediately runnable again."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    state = run_workflow(workflow_client, pid, **_DATA_PREP)

    assert state["status"] == "failed"
    assert phase_of(state, "data_preparation")["error"]
    assert _can_run_again(workflow_client, pid), "a failed workflow blocked the project"


def test_an_optional_loader_failure_is_a_warning_on_a_succeeded_phase(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain_optional_failing: Any,
) -> None:
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    state = run_workflow(workflow_client, pid, **_DATA_PREP)

    assert state["status"] == "succeeded", state
    phase = phase_of(state, "data_preparation")
    assert phase["status"] == "succeeded"
    assert phase["warning_count"] == 1
    assert "forced failure" in phase["error"]
    assert _can_run_again(workflow_client, pid)


def test_a_task_plan_that_cannot_be_persisted_does_not_strand_the_phase(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: a preparation step failing AFTER the phase exists.

    The DAG is built and persisted before anything dispatches, so a write
    failure there happens with the record already open. It must still be driven
    terminal rather than left mid-preparation.
    """
    plane = workflow_client.app.state.control_plane

    def _explode(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("simulated task-plan write failure")

    monkeypatch.setattr(plane.workflow, "create_tasks", _explode)

    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    state = run_workflow(workflow_client, pid, **_DATA_PREP)

    assert state["status"] == "failed", state
    monkeypatch.undo()
    assert _can_run_again(workflow_client, pid), "the project stayed blocked"


def test_a_phase_whose_launcher_raises_is_failed_not_left_ready(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A phase promoted to ready with nothing running it is the worst state to
    be in: the workflow reports running forever and every new request is
    refused as a conflict. The engine fails it instead."""
    import ghsci.workflow.launchers as launchers

    def _explode(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("simulated launcher outage")

    monkeypatch.setattr(launchers, "launch_run", _explode, raising=False)
    monkeypatch.setattr("ghsci.launch.run_launcher.launch_run", _explode, raising=False)

    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    state = run_workflow(workflow_client, pid, **_DATA_PREP)

    assert state["status"] == "failed", state
    assert phase_of(state, "data_preparation")["status"] == "failed"
    monkeypatch.undo()
    assert _can_run_again(workflow_client, pid)


def test_a_config_that_cannot_be_resolved_does_not_open_a_phase_it_cannot_run(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """An unresolvable configuration is caught where it is resolved. Whether
    that is a refusal at the boundary or a failed phase, what must not happen is
    a project left permanently blocked by it."""
    from ghsci.testing import make_population_source

    pid = str(uuid4())
    seed_draft(
        workflow_client,
        pid,
        workflow_config(
            tmp_path,
            population=make_population_source(
                params={"source_path": "/nope/missing.tif", "validate_as_cog": False}
            ),
        ),
    )

    status, body = start_workflow(workflow_client, pid, **_DATA_PREP)

    if status == 202:
        from tests.e2e.conftest import wait_for_workflow

        assert (
            wait_for_workflow(workflow_client, body["workflow_run_id"])["status"]
            == "failed"
        )
    else:
        assert status in (400, 409, 422), body
    assert _can_run_again(workflow_client, pid)


def test_source_update_check_is_recorded_on_the_workflow_for_audit(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Source policy is durable but does not alter configuration identity or
    planning fingerprints."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    state = run_workflow(
        workflow_client,
        pid,
        source_update_mode="check_for_updates",
        **_DATA_PREP,
    )
    assert state["status"] == "succeeded"

    plane = workflow_client.app.state.control_plane
    stored = plane.workflow.get_workflow(state["workflow_run_id"])
    assert stored is not None
    assert stored.source_update_mode == "check_for_updates"


def test_a_rejected_workflow_leaves_no_project_database_behind(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """A request refused before any phase ran must not have created project
    storage as a side effect — an empty database is indistinguishable from a
    real one to everything that lists projects."""
    pid = str(uuid4())

    status, _ = start_workflow(workflow_client, pid, **_DATA_PREP)

    assert status == 404, "an unknown project should be refused"
    project_dir = tmp_path / "projects" / pid
    assert not project_dir.exists(), f"orphan project storage at {project_dir}"
    plane = workflow_client.app.state.control_plane
    with pytest.raises(UnknownProjectError):
        plane.project_config.get_project(ProjectId(UUID(pid)))
