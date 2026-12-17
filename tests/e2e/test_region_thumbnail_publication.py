"""Publishing a data preparation draws the project's region thumbnail, and a
thumbnail that cannot be drawn never fails the run.

The home page's card shows the study area the project's prepared data covers.
It is drawn from that preparation's output, once, when the output is published.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import run_workflow, seed_draft, workflow_config

pytestmark = pytest.mark.e2e


def _prepare(client: TestClient, tmp_path: Path) -> tuple[str, dict[str, Any]]:
    project_id = str(uuid4())
    seed_draft(client, project_id, workflow_config(tmp_path))
    state = run_workflow(
        client,
        project_id,
        scope="phase_only",
        start_phase="data_preparation",
        target_phase="data_preparation",
    )
    return project_id, state


def test_publishing_draws_the_thumbnail_and_a_failed_drawing_never_fails_the_run(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn: list[str] = []

    def _explode(_plane: object, _backend: object, output_id: str) -> bool:
        drawn.append(output_id)
        raise RuntimeError("the region could not be read")

    monkeypatch.setattr("ghsci.api.workflow_wiring.record_region_thumbnail", _explode)

    project_id, state = _prepare(workflow_client, tmp_path)

    assert state["status"] == "succeeded"
    plane = workflow_client.app.state.control_plane  # type: ignore[attr-defined]
    current = plane.phase_output.get_current(project_id, "", "data_preparation")
    assert drawn == [current.current_output_id]
