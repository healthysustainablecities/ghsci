"""A phase refused at launch must reach the failure UI, as a publication failure does.

The data-preparation launch validates the configuration before any worker starts.
A refusal there failed the phase with no incident, so ``GET /runs/{id}/diagnostics``
had no cause to show and the failure screen sent the user to General whatever the
setting at fault.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import phase_of, run_workflow, seed_draft, workflow_config

pytestmark = pytest.mark.e2e


def test_a_map_projection_in_degrees_leaves_an_incident_naming_the_setting(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain,
) -> None:
    pid = str(uuid4())
    seed_draft(
        workflow_client, pid, workflow_config(tmp_path, metric_crs={"id": "EPSG:4326"})
    )
    state = run_workflow(
        workflow_client,
        pid,
        scope="phase_only",
        start_phase="data_preparation",
        target_phase="data_preparation",
    )

    assert state["status"] == "failed"
    phase = phase_of(state, "data_preparation")

    response = workflow_client.get(f"/api/v1/runs/{phase['id']}/diagnostics")
    assert response.status_code == 200, response.text
    root = response.json()["root_incident"]
    assert root is not None, "a refused launch recorded no incident"
    assert root["error_code"] == "unresolvable_config"
    # What the failure screen routes on: Settings > Study area.
    assert root["error_subtype"] == "metric_crs_invalid"


def test_a_phase_the_stopping_api_does_not_start_leaves_no_incident(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain,
) -> None:
    """It runs at the next start. An incident would outrank the cause of a later
    failure on the failure screen."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    workflow_client.app.state.worker_supervisor.shutdown()

    response = workflow_client.post(f"/api/v1/projects/{pid}/workflow-runs", json={})
    assert response.status_code < 300, response.text
    phase = phase_of(response.json(), "data_preparation")
    assert phase["status"] in ("ready", "running")

    diagnostics = workflow_client.get(f"/api/v1/runs/{phase['id']}/diagnostics").json()
    assert diagnostics["root_incident"] is None
