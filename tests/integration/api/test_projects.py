import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.server import app
from ghsci.settings.loader import get_projects_root

client = TestClient(app)


def test_list_projects_filesystem(tmp_path: Path, monkeypatch):
    root = tmp_path / "projects"
    (root / "alpha").mkdir(parents=True)
    (root / "alpha" / "config.yaml").write_text(
        "region: {name: alpha, bounds: [0,0,1,1], crs: EPSG:4326}"
    )
    (root / "beta").mkdir(parents=True)
    (root / "beta" / "config.yaml").write_text(
        "region: {name: beta, bounds: [0,0,1,1], crs: EPSG:4326}"
    )

    monkeypatch.setenv("PROJECTS_ROOT", str(root))
    response = client.get("/api/v1/projects")
    assert response.status_code == 200
    names = {item["name"] for item in response.json()}
    assert names == {"alpha", "beta"}


def test_create_project_filesystem(tmp_path: Path, monkeypatch):
    root = tmp_path / "projects"
    monkeypatch.setenv("PROJECTS_ROOT", str(root))
    request_data = {
        "name": "gamma",
        "description": "Test description",
        "region": {"bounds": [0, 0, 1, 1], "crs": "EPSG:4326", "name": "gamma"},
        "indicators": [],
        "createDirectories": True,
        "writeConfigTemplate": True,
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 201
    assert (root / "gamma").exists()
    assert (root / "gamma" / "data" / "osm").exists()
    assert (root / "gamma" / "config.yaml").exists()


def test_select_active_project_requires_config(tmp_path: Path, monkeypatch):
    root = tmp_path / "projects"
    (root / "delta").mkdir(parents=True)
    # Missing config.yaml should fail
    monkeypatch.setenv("PROJECTS_ROOT", str(root))
    response = client.post("/api/v1/projects/delta/select")
    assert response.status_code == 400
    # Create config.yaml then succeed
    (root / "delta" / "config.yaml").write_text(
        "region: {name: delta, bounds: [0,0,1,1], crs: EPSG:4326}"
    )
    response = client.post("/api/v1/projects/delta/select")
    assert response.status_code == 200


def test_get_active_project_endpoint(tmp_path: Path, monkeypatch):
    root = tmp_path / "projects"
    (root / ".meta.json").write_text('{"activeProject": "epsilon"}')
    (root / "epsilon").mkdir(parents=True)
    (root / "epsilon" / "config.yaml").write_text(
        "region: {name: epsilon, bounds: [0,0,1,1], crs: EPSG:4326}"
    )
    monkeypatch.setenv("PROJECTS_ROOT", str(root))
    response = client.get("/api/v1/projects/active")
    assert response.status_code == 200
    assert response.json()["message"] == "epsilon"


def test_projects_endpoint_returns_empty_when_no_configs(tmp_path: Path, monkeypatch):
    root = tmp_path / "projects"
    root.mkdir(parents=True)
    monkeypatch.setenv("PROJECTS_ROOT", str(root))
    response = client.get("/api/v1/projects")
    assert response.status_code == 200
    assert response.json() == []


def test_select_project_missing_dir(tmp_path: Path, monkeypatch):
    root = tmp_path / "projects"
    monkeypatch.setenv("PROJECTS_ROOT", str(root))
    response = client.post("/api/v1/projects/nonexistent/select")
    assert response.status_code == 400


def test_create_project_duplicate_name(tmp_path: Path, monkeypatch):
    root = tmp_path / "projects"
    (root / "dup").mkdir(parents=True)
    monkeypatch.setenv("PROJECTS_ROOT", str(root))
    request_data = {
        "name": "dup",
        "description": "Test",
        "region": {"bounds": [0, 0, 1, 1], "crs": "EPSG:4326", "name": "t"},
        "indicators": [],
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 400
    assert "already exists" in response.json()["detail"]
