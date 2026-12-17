"""Tier 5 — resume-after-failure drill (M6 slice 4).

Per ``19_POPULATION_VERTICAL_SLICE.md`` claim 15 + ``12_ORCHESTRATION.md``
"Idempotency at task dispatch (resume support)":

- A run interrupted mid-flight (process death, cancellation, etc.)
  leaves orphaned ``running`` result sets; reopening the project flips
  them to ``failed`` so they don't block subsequent applies.
- A re-apply with the same config produces the same end state:
  - Loaders re-run with deterministic idempotency_key, hitting the
    prior succeeded ingestion_run row when present (canonical
    writes are idempotent on source_record_ref).
  - The IndicatorWorker's duplicate-run guard reuses any prior
    succeeded indicator_result_set with the same fingerprint.

Slice 4 ships the minimum that satisfies claim 15 — the architecture's
loader-level reuse optimization (skip the data path entirely, not
just the catalog row) lands when v1.x adds per-loader DB read-back
plumbing. Documented in
``docs/architecture/M6_ACCEPTANCE.md`` (slice 6 ships that doc).
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import run_workflow, seed_draft, workflow_config

_DATA_PREP = {
    "scope": "phase_only",
    "start_phase": "data_preparation",
    "target_phase": "data_preparation",
}


def _ingestion_refs(client: TestClient, state: dict) -> dict[str, str]:
    """``{task_key: canonical_output_reference}`` for one workflow's loader tasks."""
    plane = client.app.state.control_plane
    refs: dict[str, str] = {}
    for phase in state["phases"]:
        for task in plane.workflow.list_tasks(phase["id"]):
            if task.canonical_output_reference:
                refs[task.task_key] = task.canonical_output_reference
    return refs


@pytest.mark.e2e
def test_project_backend_open_reconciles_orphaned_indicator_result_sets(
    tmp_path: Path,
) -> None:
    """Per-project reconciliation must clear stale running result_sets left by a
    killed indicator worker, not just global run/task rows."""
    from datetime import UTC, datetime

    from ghsci.settings import DeploymentConfig
    from ghsci.storage.duckdb import DuckdbBackend
    from ghsci.storage.ids import ConfigSnapshotId, ProjectId, TaskId
    from ghsci.storage.interfaces.indicator_catalog import (
        CatalogManifest,
        IndicatorDefinitionRow,
    )

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            },
            "executor": {"reconcile_orphaned_at_startup": False},
        }
    )
    pid = ProjectId(uuid4())

    backend = DuckdbBackend(deployment)
    try:
        pb = backend.open_project_backend(pid)
        pb.indicator_catalog.sync(
            CatalogManifest(
                definitions=[
                    IndicatorDefinitionRow(
                        slug="pop_per_sqkm",
                        name="Population density",
                        version="v1",
                        status="active",
                        computation_kind="direct",
                        implementation_ref="tests:pop",
                        result_grain="grid_cell",
                        value_type="numeric",
                        synced_at=datetime.now(UTC),
                    )
                ],
                inputs=[],
                dependencies=[],
                manifest_hash="h",
            )
        )
        stale = pb.indicator_result.open_result_set(
            indicator_slug="pop_per_sqkm",
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="h",
            parameters_json={},
            input_fingerprint="fp",
            code_version="test",
        )
        assert pb.indicator_result.get_result_set(stale.id).status == "running"
    finally:
        backend.close()

    recovered_deployment = deployment.model_copy(
        update={
            "executor": deployment.executor.model_copy(
                update={"reconcile_orphaned_at_startup": True}
            )
        }
    )
    recovered_backend = DuckdbBackend(recovered_deployment)
    try:
        reopened = recovered_backend.open_project_backend(pid)
        assert reopened.indicator_result.get_result_set(stale.id).status == "failed"
    finally:
        recovered_backend.close()


# NOTE (mandatory-OSM conversion): the real-loader idempotency / feature-id
# drills that used to live here — re-apply end state, changed params / changed
# bytes → distinct ingestion runs, feature-id stability — moved to
# ``tests/integration/test_real_chain_idempotency.py``. They need the real
# [Region, RasterGrid] chain driven directly through the Orchestrator (a real
# /apply now resolves the mandatory OSM chain, whose network fetch hangs).


@pytest.mark.e2e
def test_repeated_data_preparation_reuses_the_prior_ingestion_run(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain
) -> None:
    """Deterministic-key reuse: re-running an unchanged config produces loader
    tasks pointing at the SAME ingestion_run rows as the first run, rather than
    opening new ones. Two distinct workflows, one set of canonical writes.

    Read from the control plane rather than over HTTP: the workflow API's task
    summary carries execution state, not the cross-database reference, so
    ``canonical_output_reference`` — which is where the progress adapter records
    the ingestion_run id — is only reachable on the row itself.

    ``workflow_client`` binds a real ``uploads_dir``, so each run stages the
    upload into a fresh temp path: that path must not reach the idempotency key
    (Codex M6 review #18). And the two runs share one config snapshot: creation
    is idempotent on the config hash.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    first = run_workflow(workflow_client, pid, **_DATA_PREP)
    second = run_workflow(workflow_client, pid, **_DATA_PREP)
    assert first["status"] == "succeeded"
    assert second["status"] == "succeeded"
    assert second["workflow_run_id"] != first["workflow_run_id"]

    refs_a = _ingestion_refs(workflow_client, first)
    refs_b = _ingestion_refs(workflow_client, second)
    assert refs_a, "the first run recorded no ingestion_run reference"
    assert refs_a == refs_b, (
        f"loader tasks did not reuse the prior ingestion runs: {refs_a} vs {refs_b}"
    )

    snapshots = workflow_client.get(f"/api/v1/projects/{pid}/snapshots").json()
    assert snapshots["total_estimate"] == 1, snapshots
    record = snapshots["items"][0]
    assert record["config_version"] == 1
    assert len(record["config_hash"]) == 64
