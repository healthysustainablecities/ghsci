"""Tier 5 — the harness the ported workflow tests are built on.

Every module that used to drive `POST /data-preparation/run` now goes through
`workflow_client` + `seed_draft` + `run_workflow`. If those three are wrong,
the ports fail in ways that look like product bugs, so they are pinned here
directly: a workflow that succeeds, one that fails, and the conflict a second
concurrent request gets.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    phase_of,
    run_workflow,
    seed_draft,
    start_workflow,
    wait_for_workflow,
    workflow_config,
)

pytestmark = pytest.mark.e2e


def test_a_workflow_runs_its_data_preparation_phase_to_success(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain
) -> None:
    """The path every ported test takes: seed a draft, start a workflow, poll."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    state = run_workflow(
        workflow_client,
        pid,
        scope="phase_only",
        start_phase="data_preparation",
        target_phase="data_preparation",
    )

    assert state["status"] == "succeeded"
    phase = phase_of(state, "data_preparation")
    assert phase["status"] == "succeeded"
    assert phase["tasks_total"] > 0
    assert phase["tasks_succeeded"] == phase["tasks_total"]
    assert all(task["status"] == "succeeded" for task in phase["tasks"])


def test_a_failing_loader_fails_the_workflow_and_says_why(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain_failing
) -> None:
    """The negative half. Without this the success test alone would pass just as
    well against a harness that never ran anything."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    state = run_workflow(
        workflow_client,
        pid,
        scope="phase_only",
        start_phase="data_preparation",
        target_phase="data_preparation",
    )

    assert state["status"] == "failed"
    phase = phase_of(state, "data_preparation")
    assert phase["status"] == "failed"
    assert phase["error"]
    assert any(task["status"] == "failed" for task in phase["tasks"])


def test_a_second_workflow_while_one_is_active_is_a_conflict(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain
) -> None:
    """One workflow per project — the replacement for the retired apply
    endpoint's in-flight guard, and the reason ported idempotency tests must
    let the first run finish before starting a second."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    accepted, created = start_workflow(
        workflow_client,
        pid,
        scope="phase_only",
        start_phase="data_preparation",
        target_phase="data_preparation",
    )
    assert accepted == 202

    conflict, problem = start_workflow(
        workflow_client,
        pid,
        scope="phase_only",
        start_phase="data_preparation",
        target_phase="data_preparation",
    )

    # A fast stub chain can finish before the second request lands; the workflow
    # is then terminal and the second is legitimately accepted. Either answer is
    # correct — what must never happen is two active workflows for one project.
    if conflict == 409:
        assert problem["code"] == "active_workflow_exists", problem
    else:
        assert conflict in (200, 202), problem

    wait_for_workflow(workflow_client, created["workflow_run_id"])


def test_wait_for_workflow_reports_every_state_it_polled(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain
) -> None:
    """``on_state`` is how the release sweep derives per-phase timings: there is
    no SSE route on the workflow API, so the only place a transition can be
    observed is the poll itself. Pinned here with the rest of the harness
    contract because a callback that silently never fires would leave the sweep
    recording nothing and reporting success.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    accepted, created = start_workflow(
        workflow_client,
        pid,
        scope="phase_only",
        start_phase="data_preparation",
        target_phase="data_preparation",
    )
    assert accepted == 202

    seen: list[str] = []
    final = wait_for_workflow(
        workflow_client,
        created["workflow_run_id"],
        poll_interval_s=0.0,
        on_state=lambda state: seen.append(state["status"]),
    )

    assert seen, "on_state never fired"
    # The terminal state is reported too — a callback that stopped one poll
    # short would lose the transition the caller most wants to time.
    assert seen[-1] == final["status"]
    assert final["status"] == "succeeded"
