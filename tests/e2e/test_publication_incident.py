"""A publication failure must reach the failure UI, not just the server log.

Task failures record an incident through ``WorkflowProgressBackend``. Publication
ran outside that path and recorded nothing, so a workflow could fail with
``incident_count: 0`` and ``GET /runs/{id}/diagnostics`` — the one surface built
to explain a failure to a non-developer — had nothing to show.

Observed on a real city: a 36-minute Reykjavik run whose data preparation
SUCCEEDED reported only "failed", with the cause visible solely in stderr.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import phase_of, run_workflow, seed_draft, workflow_config

pytestmark = pytest.mark.e2e


def test_a_failed_publication_leaves_an_actionable_incident(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("marker write failed")

    monkeypatch.setattr("ghsci.workflow.publication.PhasePublisher.publish", _explode)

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

    response = workflow_client.get(f"/api/v1/runs/{phase['id']}/diagnostics")
    assert response.status_code == 200, response.text
    diagnostics = response.json()

    assert diagnostics["incident_count"] >= 1, (
        "a failed publication recorded no incident; the failure UI would show "
        "the user nothing at all"
    )
    root = diagnostics["root_incident"]
    assert root is not None
    # What a non-developer actually needs: a sentence and a stable code.
    assert root["user_message"].strip()
    assert root["error_code"].strip()
