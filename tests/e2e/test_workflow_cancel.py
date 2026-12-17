"""Tier 5 — cancelling a running workflow.

Replaces the cancel half of the retired `test_sse_and_cancel`. Cancellation is
now addressed by workflow rather than by run: `POST /workflow-runs/{id}/cancel`
marks the workflow `cancelling`, signals the executing phase both ways (the
supervisor for a subprocess, the event bus for an in-process one), and the
engine settles the workflow from stored state.

The SSE half of that module is gone with the endpoint — there is no event
stream on this API and the frontend polls `GET /projects/{id}/workflow-state`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    phase_of,
    seed_draft,
    start_workflow,
    wait_for_workflow,
    workflow_config,
)

pytestmark = pytest.mark.e2e

_DATA_PREP = {
    "scope": "phase_only",
    "start_phase": "data_preparation",
    "target_phase": "data_preparation",
}


def _cancel(client: TestClient, workflow_run_id: str) -> Any:
    return client.post(f"/api/v1/workflow-runs/{workflow_run_id}/cancel")


def test_cancelling_an_unknown_workflow_is_404(workflow_client: TestClient) -> None:
    response = _cancel(workflow_client, str(uuid4()))

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")


def test_a_cancelled_workflow_reaches_a_terminal_state(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Cancellation must always settle the workflow, and only once.

    The stub chain can finish before the request lands, so the outcome is
    `cancelled` or `succeeded` depending on timing — what must never happen is
    a workflow left running with nobody executing it, which is the failure the
    cancel path exists to prevent. The engine advances on cancel, so one that
    lands before the first phase got an executor settles too.

    A second cancel reports `already_terminal` and moves nothing: it used to leak
    a `threading.Event` per stale cancel, with no consumer left to clear it.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    accepted, created = start_workflow(workflow_client, pid, **_DATA_PREP)
    assert accepted == 202, created

    response = _cancel(workflow_client, created["workflow_run_id"])
    assert response.status_code == 202, response.text
    assert response.json()["status"] in ("cancellation_requested", "already_terminal")

    state = wait_for_workflow(workflow_client, created["workflow_run_id"])
    assert state["status"] in ("cancelled", "succeeded")
    assert phase_of(state, "data_preparation")["status"] in (
        "cancelled",
        "succeeded",
        "failed",
    )
    project = workflow_client.get(f"/api/v1/projects/{pid}/workflow-state").json()
    assert project["status"] == state["status"]

    again = _cancel(workflow_client, created["workflow_run_id"])
    assert again.status_code == 202, again.text
    assert again.json()["status"] == "already_terminal"
    after = workflow_client.get(
        f"/api/v1/workflow-runs/{created['workflow_run_id']}"
    ).json()
    assert after["status"] == state["status"], "a settled workflow was moved"
