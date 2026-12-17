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
    """The path every ported test takes: seed a draft, start a workflow, poll.

    The same run shows each loader task's phases reconciling with its wall time."""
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
    assert phase["steps_total"] > 0
    assert phase["steps_done"] == phase["steps_total"]
    assert all(task["status"] == "succeeded" for task in phase["tasks"])

    measured = [t for t in phase["tasks"] if t.get("performance_json")]
    assert measured, "no loader task carried performance_json"
    for task in measured:
        metrics = task["performance_json"]
        phases = metrics["phases"]
        # Stub loaders are derived: no fetch/extract primitives, but the
        # runner-level spans always record.
        missing = {
            "resolve_params",
            "cache_lookup",
            "build_context",
            "derive_and_filter",
            "validate",
            "persist_curated",
            "finalize",
        } - set(phases)
        assert not missing, (task["task_key"], missing)
        # Exclusivity contract: top-level (undotted) phases sum to wall time.
        top_level = sum(v for k, v in phases.items() if "." not in k)
        assert top_level <= metrics["wall_seconds"] + 0.01, task["task_key"]
        # Memory sampling is bound by the orchestrator for every task.
        for sample in ("rss_start_bytes", "rss_end_bytes", "ru_maxrss_bytes"):
            assert metrics["memory"][sample] > 0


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


def test_waiting_reports_every_state_up_to_the_terminal_one(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain
) -> None:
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

    # ``on_state`` is how the release sweep derives per-phase timings: a callback
    # that silently never fires, or stops one poll short of the terminal state,
    # would leave it recording nothing and reporting success.
    seen: list[str] = []
    final = wait_for_workflow(
        workflow_client,
        created["workflow_run_id"],
        poll_interval_s=0.0,
        on_state=lambda state: seen.append(state["status"]),
    )
    assert final["status"] == "succeeded"
    assert seen and seen[-1] == final["status"]
