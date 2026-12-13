"""Tier 5 — YAML import/export across the projects router."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.settings import ProjectConfig
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane


def _payload(year: int = 2024) -> dict:
    # Complete, apply-valid config via the shared factory, serialized
    # by alias so the YAML round-trips through the real config parser.
    return make_project_config(target_year=year).model_dump(mode="json", by_alias=True)


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as instance:
        yield instance


@pytest.fixture
def client(backend: Any, tmp_path: Path) -> Iterator[TestClient]:
    yield TestClient(create_app(backend, control_plane=make_control_plane(tmp_path)))


def _seed_snapshot(plane: Any, project_id: str) -> str:
    """A snapshot to export. Written straight at the repository: what is under
    test is the export's content negotiation, and running an ingest to obtain a
    row would test the ingest."""
    pid = ProjectId(UUID(project_id))
    plane.project_config.save_draft(
        pid, name="test", codename="test", config={}, create_if_absent=True
    )
    snapshot = plane.project_config.create_snapshot(
        pid,
        ProjectConfig.model_validate(_payload()),
        source="api",
        code_version="test",
    )
    return str(snapshot.id)


@pytest.mark.e2e
def test_validate_accepts_yaml_and_returns_yaml(client: TestClient) -> None:
    yaml_body = yaml.safe_dump(_payload(), sort_keys=False)
    response = client.post(
        "/api/v1/config/validate",
        content=yaml_body,
        headers={
            "Content-Type": "application/yaml",
            "Accept": "application/yaml",
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/yaml")
    rebuilt = yaml.safe_load(response.text)
    assert rebuilt["codename"] == "test"


@pytest.mark.e2e
def test_validate_accepts_json_returns_json_by_default(client: TestClient) -> None:
    response = client.post("/api/v1/config/validate", json=_payload())
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["codename"] == "test"


@pytest.mark.e2e
def test_validate_rejects_invalid_yaml_with_problem_json(
    client: TestClient,
) -> None:
    response = client.post(
        "/api/v1/config/validate",
        content="key: [unterminated\n",
        headers={"Content-Type": "application/yaml"},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "yaml_parse_error"


@pytest.mark.e2e
def test_validate_rejects_unknown_field_with_problem_json(
    client: TestClient,
) -> None:
    payload = _payload()
    payload["unexpected"] = "boom"
    response = client.post("/api/v1/config/validate", json=payload)
    assert response.status_code in (400, 422)
    body = response.json()
    assert body["code"] in ("request_validation_failed",)


@pytest.mark.e2e
def test_get_snapshot_yaml_export(client: TestClient, backend: Any) -> None:
    pid = str(uuid4())
    snapshot_id = _seed_snapshot(client.app.state.control_plane, pid)
    response = client.get(
        f"/api/v1/projects/{pid}/snapshots/{snapshot_id}",
        headers={"Accept": "application/yaml"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/yaml")
    assert response.headers["content-disposition"].startswith("attachment;")
    parsed = yaml.safe_load(response.text)
    assert parsed["codename"] == "test"


@pytest.mark.e2e
def test_get_snapshot_json_default_when_accept_omitted(
    client: TestClient, backend: Any
) -> None:
    pid = str(uuid4())
    snapshot_id = _seed_snapshot(client.app.state.control_plane, pid)
    response = client.get(f"/api/v1/projects/{pid}/snapshots/{snapshot_id}")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["id"] == snapshot_id


@pytest.mark.e2e
def test_config_schema_endpoint_returns_json_schema_with_etag(
    client: TestClient,
) -> None:
    """The generated JSON Schema is the UI contract for the YAML editor."""
    response = client.get("/api/v1/config/schema")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    schema = response.json()
    assert schema.get("title") == "ProjectConfig"
    assert "properties" in schema and "$defs" in schema
    etag = response.headers["etag"]
    # Conditional request → 304.
    not_modified = client.get("/api/v1/config/schema", headers={"If-None-Match": etag})
    assert not_modified.status_code == 304


@pytest.mark.e2e
def test_annotate_renders_readable_yaml_for_complete_config(client: TestClient) -> None:
    """`POST /config/annotate` renders a config to commented, spaced YAML and
    parses back to the same data."""
    response = client.post("/api/v1/config/annotate", json=_payload())
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/yaml")
    text = response.text
    assert any(line.strip().startswith("#") for line in text.splitlines())  # comments
    assert "" in text.splitlines()  # blank-line section spacing
    assert yaml.safe_load(text)["codename"] == "test"


@pytest.mark.e2e
def test_annotate_accepts_a_partial_draft(client: TestClient) -> None:
    """The endpoint is permissive — a partial draft (not a complete config)
    renders without a validation error."""
    partial = {
        "name": "x",
        "codename": "x",
        "region": {"kind": "place", "query": "Rome"},
    }
    response = client.post("/api/v1/config/annotate", json=partial)
    assert response.status_code == 200
    assert yaml.safe_load(response.text) == partial
