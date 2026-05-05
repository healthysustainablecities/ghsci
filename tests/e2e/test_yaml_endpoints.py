"""Tier 5 — YAML import/export across the projects router."""

from __future__ import annotations

from uuid import uuid4

import pytest
import yaml
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.memory import MemoryBackend


def _payload(year: int = 2024) -> dict:
    return {
        "name": "Atlas",
        "codename": "atlas",
        "region": {"kind": "bounds", "bbox": [-7.7, 33.4, -7.6, 33.5]},
        "metric_crs": {"id": "EPSG:32629"},
        "target_year": year,
        "country": {"code": "MA"},
        "sources": {
            "population": {
                "loader": "ghs_pop_loader",
                "preset": "ghs_pop_2023a",
                "params": {"source_path": "/tmp/pop-not-used.csv"},
            }
        },
    }


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(MemoryBackend()))


@pytest.mark.e2e
def test_apply_accepts_yaml_body(client: TestClient) -> None:
    pid = str(uuid4())
    yaml_body = yaml.safe_dump(_payload(), sort_keys=False)
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        content=yaml_body,
        headers={"Content-Type": "application/yaml"},
    )
    assert response.status_code == 202, response.text
    assert response.json()["project_id"] == pid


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
    assert rebuilt["codename"] == "atlas"


@pytest.mark.e2e
def test_validate_accepts_json_returns_json_by_default(client: TestClient) -> None:
    response = client.post("/api/v1/config/validate", json=_payload())
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["codename"] == "atlas"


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
def test_get_snapshot_yaml_export(client: TestClient) -> None:
    pid = str(uuid4())
    apply_resp = client.post(f"/api/v1/projects/{pid}/apply", json=_payload())
    snapshot_id = apply_resp.json()["snapshot_id"]
    response = client.get(
        f"/api/v1/projects/{pid}/snapshots/{snapshot_id}",
        headers={"Accept": "application/yaml"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/yaml")
    assert response.headers["content-disposition"].startswith("attachment;")
    parsed = yaml.safe_load(response.text)
    assert parsed["codename"] == "atlas"


@pytest.mark.e2e
def test_get_snapshot_json_default_when_accept_omitted(
    client: TestClient,
) -> None:
    pid = str(uuid4())
    apply_resp = client.post(f"/api/v1/projects/{pid}/apply", json=_payload())
    snapshot_id = apply_resp.json()["snapshot_id"]
    response = client.get(f"/api/v1/projects/{pid}/snapshots/{snapshot_id}")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["id"] == snapshot_id
