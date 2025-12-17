import json
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from ghsci.api.server import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def configure_projects_environment(tmp_path: Path, monkeypatch):
    root = tmp_path / "projects"
    root.mkdir(parents=True, exist_ok=True)

    db_path = tmp_path / "datastore.duckdb"
    import ghsci.api.routes.projects as projects_routes
    import ghsci.api.services.projects_service as projects_service
    import ghsci.settings as settings_mod
    from ghsci.db.conn import db_manager
    from ghsci.settings import loader as settings_loader

    # Ensure both CoreConfig instances (settings + settings.loader) resolve the same roots.
    db_manager.close()
    monkeypatch.setenv("PROJECTS_ROOT", str(root))
    monkeypatch.setenv("DB_URL", str(db_path))
    settings_loader._core = None  # type: ignore[attr-defined]
    settings_mod.reload_settings()

    app_settings = settings_mod.get_settings()
    monkeypatch.setattr(app_settings.core, "projects_root", root, raising=False)
    monkeypatch.setattr(app_settings.core, "db_dir", tmp_path, raising=False)
    monkeypatch.setattr(app_settings.core, "db_url", db_path, raising=False)
    monkeypatch.setattr(settings_loader, "get_projects_root", lambda: root)
    monkeypatch.setattr(
        projects_routes, "get_projects_root", lambda: root, raising=False
    )
    monkeypatch.setattr(
        projects_service, "get_projects_root", lambda: root, raising=False
    )

    conn = duckdb.connect(str(db_path))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS projects (id TEXT, name TEXT, description TEXT, created_at TIMESTAMP)"
    )
    conn.close()

    yield


def test_list_projects_filesystem(tmp_path: Path):
    # /projects is DB source-of-truth; insert rows
    import os

    from ghsci.db.conn import execute_write

    execute_write(
        "INSERT INTO projects (id, name, description, created_at) VALUES (?, ?, ?, now())",
        ("id-alpha", "alpha", "a"),
    )
    execute_write(
        "INSERT INTO projects (id, name, description, created_at) VALUES (?, ?, ?, now())",
        ("id-beta", "beta", "b"),
    )

    response = client.get("/api/v1/projects")
    assert response.status_code == 200
    names = {item["name"] for item in response.json()}
    assert names == {"alpha", "beta"}
    for item in response.json():
        assert "id" in item


def test_create_project_filesystem(tmp_path: Path):
    root = tmp_path / "projects"
    request_data = {
        "name": "gamma",
        "description": "Test description",
        "indicators": [],
        "config": {
            "region": {
                "type": "bounds",
                "bounds": [0, 0, 1, 1],
                "crs": "EPSG:4326",
                "name": "gamma",
            }
        },
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 201
    payload = response.json()
    assert payload["name"] == "gamma"
    assert payload["description"] == "Test description"
    assert payload["region"]["name"] == "gamma"
    assert "id" in payload
    assert "createdAt" in payload

    assert response.headers["Location"] == "/api/v1/projects/gamma"

    gamma_dir = root / "gamma"
    assert gamma_dir.exists()
    assert (gamma_dir / "config.yaml").exists()
    assert (gamma_dir / "data" / "osm").exists()
    assert (gamma_dir / "data" / "population").exists()
    assert (gamma_dir / "data" / "pois").exists()
    assert (gamma_dir / "data" / "regions").exists()
    assert (gamma_dir / "output").exists()


def test_select_active_project_requires_config(tmp_path: Path):
    root = tmp_path / "projects"
    (root / "delta").mkdir(parents=True)
    # Missing config.yaml should fail
    response = client.post("/api/v1/projects/delta/select")
    assert response.status_code == 400
    # Create config.yaml then succeed
    (root / "delta" / "config.yaml").write_text(
        "region: {name: delta, type: bounds, bounds: [0,0,1,1], crs: EPSG:4326}"
    )
    response = client.post("/api/v1/projects/delta/select")
    assert response.status_code == 204


def test_get_active_project_endpoint(tmp_path: Path):
    root = tmp_path / "projects"
    # Active project is stored as UUID under activeProjectId
    (root / ".meta.json").write_text('{"activeProjectId": "id-epsilon"}')
    (root / "epsilon").mkdir(parents=True)
    (root / "epsilon" / "config.yaml").write_text(
        "region: {name: epsilon, type: bounds, bounds: [0,0,1,1], crs: EPSG:4326}"
    )
    from ghsci.db.conn import execute_write

    execute_write(
        "INSERT INTO projects (id, name, description, created_at) VALUES (?, ?, ?, now())",
        ("id-epsilon", "epsilon", "e"),
    )
    response = client.get("/api/v1/projects/active")
    assert response.status_code == 200
    assert response.json()["message"] == "epsilon"


def test_projects_endpoint_returns_empty_when_no_configs(tmp_path: Path):
    root = tmp_path / "projects"
    root.mkdir(parents=True, exist_ok=True)
    response = client.get("/api/v1/projects")
    assert response.status_code == 200
    assert response.json() == []


def test_select_project_missing_dir(tmp_path: Path):
    response = client.post("/api/v1/projects/nonexistent/select")
    assert response.status_code == 404


def test_create_project_duplicate_name(tmp_path: Path):
    root = tmp_path / "projects"
    (root / "dup").mkdir(parents=True)
    request_data = {
        "name": "dup",
        "description": "Test",
        "indicators": [],
        "config": {
            "region": {
                "type": "bounds",
                "bounds": [0, 0, 1, 1],
                "crs": "EPSG:4326",
                "name": "dup",
            }
        },
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 409
    body = response.json()
    msg = body.get("detail") or body.get("message") or json.dumps(body)
    assert "already exists" in msg


def test_create_project_invalid_name(tmp_path: Path):
    request_data = {
        "name": "invalid name",
        "description": "Test",
        "region": {"bounds": [0, 0, 1, 1], "crs": "EPSG:4326", "name": "region"},
        "indicators": [],
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 422


def test_create_project_invalid_region_bounds(tmp_path: Path):
    request_data = {
        "name": "valid-name",
        "description": "Test",
        "region": {"bounds": [1, 1, 0, 0], "crs": "EPSG:4326", "name": "region"},
        "indicators": [],
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 422


def test_create_project_invalid_geometry_not_geojson(tmp_path: Path):
    request_data = {
        "name": "geom-bad-json",
        "description": "Test",
        "region": {
            "name": "r1",
            "crs": "EPSG:4326",
            # Not a valid GeoJSON Feature/Geometry
            "geometry": {"unexpected": "value"},
        },
        "indicators": [],
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 422


def test_create_project_invalid_geometry_type_linestring(tmp_path: Path):
    request_data = {
        "name": "geom-linestring",
        "description": "Test",
        "region": {
            "name": "r1",
            "crs": "EPSG:4326",
            "geometry": {
                "type": "LineString",
                "coordinates": [[0, 0], [1, 1]],
            },
        },
        "indicators": [],
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 422


def test_create_project_geometry_and_bounds_together_should_fail(tmp_path: Path):
    request_data = {
        "name": "geom-and-bounds",
        "description": "Test",
        "region": {
            "name": "r1",
            "crs": "EPSG:4326",
            "bounds": [0, 0, 1, 1],
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
            },
        },
        "indicators": [],
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 422


def test_create_project_missing_geometry_and_bounds_should_fail(tmp_path: Path):
    request_data = {
        "name": "missing-region-shape",
        "description": "Test",
        "region": {
            "name": "r1",
            "crs": "EPSG:4326",
        },
        "indicators": [],
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 422


def test_create_project_missing_crs_should_fail(tmp_path: Path):
    request_data = {
        "name": "missing-crs",
        "description": "Test",
        "region": {
            "name": "r1",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
            },
        },
        "indicators": [],
    }
    response = client.post("/api/v1/projects", json=request_data)
    assert response.status_code == 422
