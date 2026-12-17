"""Tier 5 — ``Idempotency-Key`` on ``POST /api/v1/projects/{id}/workflow-runs``.

The guarantee outlived its implementation. It used to be an in-memory response
cache in ``api/idempotency.py`` that replayed the stored HTTP body; that module
was unwired and has been deleted. Idempotency now lives in the control plane —
``workflow_runs.idempotency_key`` under a partial unique index — so a retry
returns the *same workflow*, and the answer survives a restart in a way the
in-memory store never could.

The format check the deleted store performed lives on the route now: a key that
is not a UUIDv4 or v7 is refused with a 400, before anything is read, mirrored
or frozen.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from tests.e2e.conftest import seed_draft, wait_for_workflow, workflow_config

pytestmark = pytest.mark.e2e

_KEY_V7 = "018f0c1f-7b2c-7c5e-8aaa-1d2c3a4b5c6d"
_KEY_V4 = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"

# Ingest only: an indicator phase would need a completed ingest to schedule
# against, and none of these cases are about what the workflow does.
_DATA_PREP = {
    "scope": "phase_only",
    "start_phase": "data_preparation",
    "target_phase": "data_preparation",
}


def _post(
    client: TestClient, project_id: str, *, key: str | None = None, **body: Any
) -> Response:
    # `is not None`, not truthiness: an empty key must actually reach the route,
    # since "sent but blank" is precisely the case the format check exists for.
    return client.post(
        f"/api/v1/projects/{project_id}/workflow-runs",
        json={**_DATA_PREP, **body},
        headers={} if key is None else {"Idempotency-Key": key},
    )


def test_a_key_names_one_workflow(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """A retried POST returns the workflow the first one started, a different
    request under the same key is refused, and another key starts another run."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    first = _post(workflow_client, pid, key=_KEY_V7)
    assert first.status_code == 202, first.text
    started = first.json()["workflow_run_id"]

    retry = _post(workflow_client, pid, key=_KEY_V7)
    assert retry.status_code == 202, retry.text
    assert retry.json()["workflow_run_id"] == started

    # Returning the first workflow here would hide a client bug behind a
    # success. 422, as draft-ietf-httpapi-idempotency-key-header asks: the
    # request is well-formed, and no retry of it can succeed.
    conflict = _post(workflow_client, pid, key=_KEY_V7, recompute_policy="always")
    assert conflict.status_code == 422, conflict.text
    assert conflict.headers["content-type"].startswith("application/problem+json")
    assert conflict.json()["code"] == "idempotency_key_conflict"

    # A project has only one workflow in flight, so the first must end.
    wait_for_workflow(workflow_client, started)
    other = _post(workflow_client, pid, key=_KEY_V4)
    assert other.status_code == 202, other.text
    assert other.json()["workflow_run_id"] != started
    wait_for_workflow(workflow_client, other.json()["workflow_run_id"])


def test_a_rejected_key_starts_nothing_and_freezes_nothing(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """The refusal comes before the draft is read, mirrored or snapshotted, so a
    client mistake costs a round trip and leaves no trace. An empty header is a
    KEY, not the absence of one: a client whose templated value came out blank
    would have its next run silently answered with the first workflow. The whole
    grammar is in ``unit/api/test_idempotency_convention.py``."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    for key in ("", "nope"):
        response = _post(workflow_client, pid, key=key)
        assert response.status_code == 400, f"{key!r}: {response.text}"
        assert response.headers["content-type"].startswith("application/problem+json")
        assert response.json()["code"] == "invalid_idempotency_key"

    assert workflow_client.get(f"/api/v1/projects/{pid}/workflow-state").json() is None
    snapshots = workflow_client.get(f"/api/v1/projects/{pid}/snapshots").json()
    assert snapshots["total_estimate"] == 0, snapshots
