"""Artifact-driven workspace manifest HTTP contract."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    open_running_data_preparation,
)


@pytest.mark.integration
def test_workspace_manifest_is_one_stable_capability_read(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        project_id = ProjectId(uuid4())
        config = make_project_config()
        backend.project_config.save_draft(
            project_id,
            name=config.name,
            codename=config.codename,
            config=config.model_dump(mode="json"),
            create_if_absent=True,
        )
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        client = TestClient(app)

        response = client.get(f"/api/v1/projects/{project_id}/workspace")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["schema_version"] == 1
        assert body["project_id"] == str(project_id)
        assert body["condition"] == "missing"
        assert body["readiness"] == {
            "configured": True,
            "runnable": True,
            "blockers": [],
        }
        assert body["actions"] == ["run_workflow"]
        assert body["prepared_layers"]["status"] == "absent"
        assert body["map_indicators"]["status"] == "absent"
        assert body["city_indicators"]["status"] == "absent"
        assert body["reports"] == {"status": "absent", "items": []}
        phases = {phase["key"]: phase for phase in body["phases"]}
        assert phases["data_preparation"]["available"] is True
        assert phases["indicator_computation"]["available"] is True
        assert phases["report_generation"]["available"] is False
        assert phases["report_generation"]["unavailable_reason"]

        etag = response.headers["etag"]
        cached = client.get(
            f"/api/v1/projects/{project_id}/workspace",
            headers={"If-None-Match": etag},
        )
        assert cached.status_code == 304


@pytest.mark.integration
def test_incomplete_draft_has_no_runnable_action(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        project_id = ProjectId(uuid4())
        backend.project_config.save_draft(
            project_id,
            name="Incomplete",
            codename="incomplete",
            config={"name": "Incomplete"},
            create_if_absent=True,
        )
        client = TestClient(
            attach_workflow_plane(
                create_app(backend, control_plane=make_control_plane(tmp_path))
            )
        )

        response = client.get(f"/api/v1/projects/{project_id}/workspace")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["condition"] == "incomplete"
        assert body["readiness"]["configured"] is False
        assert body["readiness"]["runnable"] is False
        assert body["readiness"]["blockers"] == ["invalid_project_config"]
        assert body["actions"] == []


@pytest.mark.integration
def test_unknown_project_is_not_an_empty_workspace(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            attach_workflow_plane(
                create_app(backend, control_plane=make_control_plane(tmp_path))
            )
        )

        response = client.get(f"/api/v1/projects/{uuid4()}/workspace")

        assert response.status_code == 404
        assert response.json()["code"] == "not_found"


@pytest.mark.integration
def test_projection_read_failure_is_not_translated_to_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with duckdb_backend(tmp_path) as backend:
        project_id = ProjectId(uuid4())
        config = make_project_config()
        backend.project_config.save_draft(
            project_id,
            name=config.name,
            codename=config.codename,
            config=config.model_dump(mode="json"),
            create_if_absent=True,
        )

        def fail_read(_project_id: ProjectId) -> None:
            raise RuntimeError("configuration store unavailable")

        monkeypatch.setattr(backend.project_config, "get_draft", fail_read)
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        client = TestClient(app, raise_server_exceptions=False)

        response = client.get(f"/api/v1/projects/{project_id}/workspace")

        assert response.status_code == 500
        assert response.json()["code"] == "internal_error"


@pytest.mark.integration
def test_a_running_data_preparation_reports_its_layers_as_updating(
    tmp_path: Path,
) -> None:
    """The signal the Explore map clears itself on.

    While a phase rebuilds them, the layers on screen are the PREVIOUS
    generation's — about to be replaced. The map withholds them for the
    duration and puts them back when the new generation publishes, and the
    only thing it keys that on is this status. Nothing covered it, so the
    frontend's clearing behaviour rested on an untested string.

    Per COMPONENT, deliberately: a data-preparation run says nothing about the
    indicators, which are reported stale rather than updating so an indicator
    run does not blank the input layers too.
    """

    with duckdb_backend(tmp_path) as backend:
        project_id = ProjectId(uuid4())
        config = make_project_config()
        backend.project_config.save_draft(
            project_id,
            name=config.name,
            codename=config.codename,
            config=config.model_dump(mode="json"),
            create_if_absent=True,
        )
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        open_running_data_preparation(app.state.control_plane, project_id)
        client = TestClient(app)

        body = client.get(f"/api/v1/projects/{project_id}/workspace").json()

        assert body["prepared_layers"]["status"] == "updating", body["prepared_layers"]
