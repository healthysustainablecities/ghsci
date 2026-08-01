"""Tier 5 — ``DELETE /api/v1/projects/{id}`` route behaviour."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.settings.examples import LAS_PALMAS_EXAMPLE_CODENAME
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend


@pytest.mark.e2e
def test_delete_project_returns_204_and_removes_it(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(create_app(backend))
        pid = str(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft", json={"name": "Atlas", "codename": "atlas"}
        )
        assert pid in {p["project_id"] for p in client.get("/api/v1/projects").json()}

        resp = client.delete(f"/api/v1/projects/{pid}")
        assert resp.status_code == 204, resp.text
        assert resp.content == b""
        assert pid not in {
            p["project_id"] for p in client.get("/api/v1/projects").json()
        }


@pytest.mark.e2e
def test_delete_builtin_example_returns_403(tmp_path: Path) -> None:
    """The seeded Las Palmas fixture is protected — the DELETE route refuses it
    (403) even though ``backend.delete_project`` itself would remove it (that's
    what factory reset relies on). Also confirms ``seed_builtin_examples=True``
    actually seeds via ``create_app``."""
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(create_app(backend, seed_builtin_examples=True))
        example = next(
            p
            for p in client.get("/api/v1/projects").json()
            if p["codename"] == LAS_PALMAS_EXAMPLE_CODENAME
        )

        resp = client.delete(f"/api/v1/projects/{example['project_id']}")
        assert resp.status_code == 403, resp.text
        assert resp.json()["code"] == "protected_project"
        # Still present after the refused delete.
        assert example["project_id"] in {
            p["project_id"] for p in client.get("/api/v1/projects").json()
        }


@pytest.mark.e2e
def test_delete_unknown_project_returns_404(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(create_app(backend))
        resp = client.delete(f"/api/v1/projects/{uuid4()}")
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"


@pytest.mark.e2e
def test_delete_in_flight_project_returns_409(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(create_app(backend))
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        backend.project_config.save_intent(pid, cfg)
        snap = backend.project_config.create_snapshot(
            pid, cfg, source="api", code_version="t"
        )
        backend.run.open_run(
            project_id=pid,
            config_snapshot_id=snap.id,
            kind="data_preparation",
            intent_json={},
            scenario_id=None,
            created_by="t",
            code_version="t",
        )
        resp = client.delete(f"/api/v1/projects/{pid}")
        assert resp.status_code == 409
        assert resp.json()["code"] == "conflict"
