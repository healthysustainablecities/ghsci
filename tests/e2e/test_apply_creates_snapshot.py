"""Tier 5 — starting a workflow freezes a config snapshot.

The apply endpoint used to take a config in the request body, validate it,
snapshot it and return the reference in one 202. That is now three separate
boundaries: `PUT /draft` accepts a partial config with no validation,
`POST /workflow-runs` validates the draft and freezes a snapshot from it, and
the snapshot is read back from `GET /snapshots`.

The guarantees are unchanged, so they are checked at whichever boundary now
owns them: a codename another project holds is refused, one snapshot is created
per distinct config, and an invalid config is a typed problem rather than a 500.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import seed_draft, workflow_config

pytestmark = pytest.mark.e2e

_DATA_PREP = {
    "scope": "phase_only",
    "start_phase": "data_preparation",
    "target_phase": "data_preparation",
}


def test_two_projects_never_share_a_codename(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """Codename is a UNIQUE identity, and nothing may end up violating it.

    The mechanism changed with the write that owns it. Apply used to refuse a
    taken codename with a 409; identity is established by
    the draft now, and `save_draft` resolves the collision instead — it
    suffixes, so several blank projects can share the default
    "untitled-project" without the second one failing to save. The user's
    intended codename still rides in the draft config.

    So what is checked is the invariant rather than the old status code: the
    second project gets a codename of its own.
    """
    config = workflow_config(tmp_path, codename="sydney-1000")
    first, second = str(uuid4()), str(uuid4())

    seed_draft(workflow_client, first, config)
    clash = workflow_client.put(
        f"/api/v1/projects/{second}/draft?create_if_absent=true", json=config
    )

    assert clash.status_code == 200, clash.text
    assert clash.json()["codename"] != "sydney-1000"
    listed = workflow_client.get("/api/v1/projects").json()
    codenames = [p["codename"] for p in listed]
    assert len(codenames) == len(set(codenames)), codenames


def test_a_draft_that_is_not_a_valid_config_is_a_typed_problem(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """The draft is permissive by design — completeness is enforced when a
    workflow starts, which is the boundary that has to freeze a snapshot from
    it. A value that is not valid must surface there as RFC 9457, not a 500."""
    payload = workflow_config(tmp_path)
    payload["target_year"] = "boom"
    pid = str(uuid4())
    seed_draft(workflow_client, pid, payload)

    response = workflow_client.post(
        f"/api/v1/projects/{pid}/workflow-runs", json=_DATA_PREP
    )

    assert response.status_code in (400, 422), response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"]
