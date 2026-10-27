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

_KEY_A = "018f0c1f-7b2c-7c5e-8aaa-1d2c3a4b5c6d"
_KEY_B = "018f0c20-1234-7c5e-8aaa-1d2c3a4b5c6d"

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


def test_missing_idempotency_key_is_allowed(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """The header is optional — a client that never retries need not send one."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    response = _post(workflow_client, pid)

    assert response.status_code == 202, response.text
    wait_for_workflow(workflow_client, response.json()["workflow_run_id"])


def test_a_retry_with_the_same_key_returns_the_same_workflow(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """The replacement for the old cached-response replay.

    What is guaranteed is no longer a byte-identical body but the thing that
    body identified: a retried POST must not start a second run.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    first = _post(workflow_client, pid, key=_KEY_A)
    second = _post(workflow_client, pid, key=_KEY_A)

    assert first.status_code == 202, first.text
    assert second.status_code == 202, second.text
    assert second.json()["workflow_run_id"] == first.json()["workflow_run_id"]
    wait_for_workflow(workflow_client, first.json()["workflow_run_id"])


def test_the_same_key_with_a_different_request_is_refused(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Returning the first workflow for a different second request would hide a
    client bug behind a success. 422, as draft-ietf-httpapi-idempotency-key-header
    asks: the request is well-formed, and no retry of it can succeed."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    first = _post(workflow_client, pid, key=_KEY_A)
    assert first.status_code == 202, first.text

    conflict = _post(workflow_client, pid, key=_KEY_A, recompute_policy="always")

    assert conflict.status_code == 422, conflict.text
    assert conflict.headers["content-type"].startswith("application/problem+json")
    assert conflict.json()["code"] == "idempotency_key_conflict"
    wait_for_workflow(workflow_client, first.json()["workflow_run_id"])


def test_distinct_keys_create_distinct_workflows(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Two genuinely separate requests stay separate.

    The first has to reach a terminal state before the second is accepted: a
    project may have only one workflow in flight, a constraint the per-request
    apply endpoint did not impose.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    first = _post(workflow_client, pid, key=_KEY_A)
    assert first.status_code == 202, first.text
    wait_for_workflow(workflow_client, first.json()["workflow_run_id"])

    second = _post(workflow_client, pid, key=_KEY_B)

    assert second.status_code == 202, second.text
    assert second.json()["workflow_run_id"] != first.json()["workflow_run_id"]
    wait_for_workflow(workflow_client, second.json()["workflow_run_id"])


@pytest.mark.parametrize(
    ("key", "why"),
    [
        (
            "",
            "an empty header is a KEY, not the absence of one — a client whose "
            "templated value came out blank would have its next run silently "
            "answered with the first workflow",
        ),
        ("   ", "whitespace is no more unique than empty"),
        ("1", "a short key collides trivially between callers on one project"),
        ("retry", "the shape a human types, and the shape two of them share"),
        (
            "018f0c1f7b2c7c5e8aaa1d2c3a4b5c6d",
            "a UUID without hyphens is not the canonical form the header specifies",
        ),
        (
            "018f0c1f-7b2c-1c5e-8aaa-1d2c3a4b5c6d",
            "v1 is derived from time and MAC, so a caller can repeat it",
        ),
        ("zzzzzzzz-7b2c-7c5e-8aaa-1d2c3a4b5c6d", "right shape, not hex"),
    ],
)
def test_a_key_that_is_not_a_uuid_is_refused(
    workflow_client: TestClient, tmp_path: Path, key: str, why: str
) -> None:
    """The header only means anything if the value cannot be collided on by
    accident, and every way a weak key fails is silent."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    response = _post(workflow_client, pid, key=key)

    assert response.status_code == 400, f"{why}: {response.text}"
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == "invalid_idempotency_key"


def test_a_rejected_key_starts_nothing_and_freezes_nothing(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """The refusal comes before the draft is read, mirrored or snapshotted, so a
    client mistake costs a round trip and leaves no trace."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    assert _post(workflow_client, pid, key="nope").status_code == 400

    assert workflow_client.get(f"/api/v1/projects/{pid}/workflow-state").json() is None
    snapshots = workflow_client.get(f"/api/v1/projects/{pid}/snapshots").json()
    assert snapshots["total_estimate"] == 0, snapshots


# Literals, not `uuid4()`: a parametrize list is evaluated at COLLECTION time,
# so a generated value gives each xdist worker a different test id and the run
# aborts with "Different tests were collected between gw1 and gw12".
_KEY_V4 = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"


@pytest.mark.parametrize("key", [_KEY_A, _KEY_B, _KEY_V4])
def test_a_uuid_key_is_accepted(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any, key: str
) -> None:
    """The check must not have narrowed what legitimately works — `_KEY_A` and
    `_KEY_B` are v7, `_KEY_V4` is v4."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    response = _post(workflow_client, pid, key=key)

    assert response.status_code == 202, response.text
    wait_for_workflow(workflow_client, response.json()["workflow_run_id"])
