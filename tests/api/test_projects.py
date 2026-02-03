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


@pytest.mark.integration
def test_get_project_details_and_bounds(client, create_project):
    name = create_project["name"]

    resp = client.get(f"/api/v1/projects/{name}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["name"] == name
    assert data["exists"] is True

    bounds_resp = client.get(f"/api/v1/projects/{name}/region/bounds")
    assert bounds_resp.status_code == 200
    bounds = bounds_resp.json()
    assert all(k in bounds for k in ["west", "south", "east", "north"])


@pytest.mark.integration
def test_project_files_list_and_upload(client, create_project):
    from ghsci.settings.loader import get_projects_root

    name = create_project["name"]
    projects_root = get_projects_root()
    project_dir = projects_root / name
    data_dir = project_dir / "data" / "regions"
    data_dir.mkdir(parents=True, exist_ok=True)
    sample_path = data_dir / "sample.geojson"
    sample_path.write_text('{"type":"FeatureCollection","features":[]}')

    list_resp = client.get(f"/api/v1/projects/{name}/files")
    assert list_resp.status_code == 200
    files = list_resp.json().get("files", [])
    assert any(f.get("path", "").endswith("sample.geojson") for f in files)

    upload_resp = client.post(
        f"/api/v1/projects/{name}/files/upload",
        data={"kind": "region"},
        files={
            "file": (
                "upload.geojson",
                b'{"type":"FeatureCollection","features":[]}',
                "application/json",
            )
        },
    )
    assert upload_resp.status_code == 200
    uploaded = upload_resp.json()
    assert "path" in uploaded

    list_after = client.get(f"/api/v1/projects/{name}/files")
    assert list_after.status_code == 200
    files_after = list_after.json().get("files", [])
    assert any(f.get("path", "").endswith("upload.geojson") for f in files_after)


@pytest.mark.integration
def test_project_delete(client, create_project):
    name = create_project["name"]

    delete_resp = client.delete(f"/api/v1/projects/{name}")
    assert delete_resp.status_code == 204

    get_resp = client.get(f"/api/v1/projects/{name}")
    assert get_resp.status_code == 200
    assert get_resp.json().get("exists") is False


@pytest.mark.integration
def test_admin_projects_filesystem_and_prune(client):
    fs_resp = client.get("/api/v1/admin/projects/filesystem")
    assert fs_resp.status_code == 200
    assert isinstance(fs_resp.json(), list)

    prune_resp = client.post(
        "/api/v1/admin/projects/reconcile/prune", params={"dry_run": True}
    )
    assert prune_resp.status_code == 200
    data = prune_resp.json()
    assert "deleted" in data
    assert "would_delete" in data
