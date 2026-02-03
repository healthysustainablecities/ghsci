import uuid

import pytest


@pytest.mark.integration
def test_create_project_success(client, create_project_payload, clear_active_project):
    resp = client.post("/api/v1/projects", json=create_project_payload)
    assert resp.status_code == 201
    assert resp.headers.get("Location")
    data = resp.json()
    assert data["name"] == create_project_payload["name"]


@pytest.mark.integration
def test_create_project_duplicate(client, minimal_config, clear_active_project):
    payload = {
        "name": f"test_project_{uuid.uuid4().hex[:8]}",
        "description": "Test project",
        "config": minimal_config,
    }
    resp1 = client.post("/api/v1/projects", json=payload)
    assert resp1.status_code == 201
    resp2 = client.post("/api/v1/projects", json=payload)
    assert resp2.status_code == 409


@pytest.mark.integration
def test_create_project_invalid_name(client, minimal_config, clear_active_project):
    payload = {
        "name": "bad name",
        "description": "Test",
        "config": minimal_config,
    }
    resp = client.post("/api/v1/projects", json=payload)
    assert resp.status_code == 422


@pytest.mark.integration
def test_active_project_flow(client, minimal_config, clear_active_project):
    resp = client.get("/api/v1/projects/active")
    assert resp.status_code == 200
    assert resp.json().get("message") in ("", None)

    payload = {
        "name": f"test_project_{uuid.uuid4().hex[:8]}",
        "description": "Test project",
        "config": minimal_config,
    }
    create_resp = client.post("/api/v1/projects", json=payload)
    assert create_resp.status_code == 201
    name = create_resp.json()["name"]

    select_resp = client.post(f"/api/v1/projects/{name}/select")
    assert select_resp.status_code == 204

    active_resp = client.get("/api/v1/projects/active")
    assert active_resp.status_code == 200
    assert active_resp.json().get("message") == name
