"""Tier 5 — a request that could not get the tables every project shares.

On Postgres a new project's partitions wait for other projects' writes, and the
wait can run out. The 409 must be true: nothing was created, nothing was started,
and the same request succeeds later.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.storage.interfaces.project_config import (
    ProjectRecord,
    SharedTablesBusyError,
)
from tests.e2e.conftest import seed_draft, start_workflow, workflow_config

pytestmark = pytest.mark.e2e

_SENTENCE = "Another project's data is being written. Try again in a minute."


class _BusyOnce:
    """An anchor whose first wait runs out."""

    def __init__(self) -> None:
        self.calls = 0

    def ensure(self, record: ProjectRecord) -> None:
        self.calls += 1
        if self.calls == 1:
            raise SharedTablesBusyError(str(record.id))


@pytest.fixture
def busy(workflow_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Any:
    def arm() -> None:
        backend = workflow_client.app.state.maintenance_backend  # type: ignore[attr-defined]
        monkeypatch.setattr(backend, "project_anchor", _BusyOnce())

    return arm


def _names(client: TestClient) -> list[str]:
    return sorted(p["name"] for p in client.get("/api/v1/projects").json())


def test_a_refused_create_or_copy_leaves_nothing_behind(
    workflow_client: TestClient, tmp_path: Path, busy: Any
) -> None:
    source = str(uuid4())
    seed_draft(workflow_client, source, workflow_config(tmp_path))
    before = _names(workflow_client)

    def copy() -> Any:
        # As the page sends it: every press picks a new id.
        return workflow_client.post(
            f"/api/v1/projects/{source}/duplicate",
            json={"project_id": str(uuid4()), "name": "Copy"},
        )

    def create() -> Any:
        return workflow_client.put(
            f"/api/v1/projects/{uuid4()}/draft?create_if_absent=true",
            json={"name": "New", "codename": "new"},
        )

    for request in (copy, create):
        busy()
        refused = request()
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == _SENTENCE
        assert _names(workflow_client) == before

    assert copy().status_code == 201
    assert create().status_code == 200
    assert _names(workflow_client) == sorted([*before, "Copy", "New"])


def test_a_refused_run_is_not_left_for_the_sweep_to_start(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any, busy: Any
) -> None:
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    phases = {
        "scope": "phase_only",
        "start_phase": "data_preparation",
        "target_phase": "data_preparation",
    }
    busy()

    status, body = start_workflow(workflow_client, pid, **phases)

    assert status == 409, body
    assert body["detail"] == _SENTENCE
    plane = workflow_client.app.state.control_plane  # type: ignore[attr-defined]
    assert plane.workflow.list_non_terminal_workflows() == []
    status, body = start_workflow(workflow_client, pid, **phases)
    assert status == 202, body
