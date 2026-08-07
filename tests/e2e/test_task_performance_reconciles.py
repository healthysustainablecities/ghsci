"""Persisted task telemetry is complete enough to diagnose a slow phase.

Drives the real workflow endpoint + orchestrator over the stub loader chain
and pins the v2 telemetry contract: split top-level phases that sum to task
wall time (performance.py's exclusivity convention), plus opt-in memory
samples. If either regresses, per-phase optimization work loses its
measurement source.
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
    workflow_config,
)

pytestmark = pytest.mark.e2e


def test_loader_task_phases_reconcile_with_wall_time(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain
) -> None:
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

    tasks = phase_of(state, "data_preparation")["tasks"]
    measured = [t for t in tasks if t.get("performance_json")]
    assert measured, "no loader task carried performance_json"

    for task in measured:
        metrics = task["performance_json"]
        phases = metrics["phases"]

        # The split spans exist (stub loaders are derived: no fetch/extract
        # primitives, but the runner-level spans always record).
        for expected in (
            "resolve_params",
            "cache_lookup",
            "build_context",
            "derive_and_filter",
            "validate",
            "persist_curated",
            "finalize",
        ):
            assert expected in phases, (
                f"task {task['task_key']} missing phase {expected!r}: {phases}"
            )

        # Exclusivity contract: top-level (undotted) phases sum to wall time.
        # The recorder starts slightly before run_one and snapshots slightly
        # after it, so the sum is bounded by wall and close to it.
        top_level = sum(v for k, v in phases.items() if "." not in k)
        wall = metrics["wall_seconds"]
        assert top_level <= wall + 0.01, (
            f"task {task['task_key']}: phases {top_level:.4f}s exceed wall {wall:.4f}s"
        )

        # Memory sampling is bound by the orchestrator for every task.
        memory = metrics["memory"]
        assert memory["rss_start_bytes"] > 0
        assert memory["rss_end_bytes"] > 0
        assert memory["ru_maxrss_bytes"] > 0
