import json
import os
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import duckdb
import pytest
from fastapi.testclient import TestClient

import ghsci.settings as settings_mod
from ghsci.api.server import app
from ghsci.api.services.run_store import RunStore
from ghsci.api.utils.serialization import stable_json_sha256

client = TestClient(app)


@pytest.fixture(autouse=True)
def configure_env(tmp_path: Path, monkeypatch):
    projects_root = tmp_path / "projects"
    projects_root.mkdir(parents=True, exist_ok=True)

    db_path = tmp_path / "datastore.duckdb"

    # Ensure DB/settings resolve to tmp paths
    import ghsci.settings.loader as settings_loader
    from ghsci.db.conn import db_manager

    db_manager.close()
    monkeypatch.setenv("PROJECTS_ROOT", str(projects_root))
    monkeypatch.setenv("DB_URL", str(db_path))
    settings_loader._core = None  # type: ignore[attr-defined]
    settings_mod.reload_settings()

    # Minimal schema for this test: projects + runs
    conn = duckdb.connect(str(db_path))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS projects (id TEXT, name TEXT, description TEXT, created_at TIMESTAMP)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS runs (
            run_id VARCHAR PRIMARY KEY,
            project_id VARCHAR NOT NULL,
            requested_indicator_id VARCHAR NOT NULL,
            run_key VARCHAR NOT NULL,
            allow_duplicate BOOLEAN NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            status VARCHAR NOT NULL,
            error VARCHAR,
            context VARCHAR
        )
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_runs_project_run_key ON runs(project_id, run_key)"
    )
    conn.close()

    yield

    db_manager.close()


def test_settings_changes_apply_to_subsequent_run_submissions(tmp_path: Path):
    projects_root = Path(os.environ["PROJECTS_ROOT"])
    db_path = Path(os.environ["DB_URL"])

    # Create project dir + config.yaml (v1)
    project_id = "proj-1"
    project_name = "alpha"
    project_dir = projects_root / project_name
    project_dir.mkdir(parents=True, exist_ok=True)

    (projects_root / ".meta.json").write_text(
        json.dumps({"activeProjectId": project_id})
    )
    (project_dir / "config.yaml").write_text(
        "\n".join(
            [
                "region:",
                "  name: alpha",
                "  type: bounds",
                "  bounds: [0, 0, 1, 1]",
                "  crs: EPSG:4326",
                "crs: EPSG:4326",
            ]
        )
    )

    # Insert project row
    conn = duckdb.connect(str(db_path))
    conn.execute(
        "INSERT INTO projects (id, name, description, created_at) VALUES (?, ?, ?, now())",
        (
            project_id,
            project_name,
            "test",
        ),
    )
    conn.close()

    dummy_schema = MagicMock()
    dummy_schema.parameters = {}
    dummy_schema.input_layers = {"test_layer": MagicMock()}

    async def _submit_run_side_effect(
        *,
        indicator_id: str,
        request,
        project_id: str,
        run_context: dict,
        allow_duplicate: bool,
    ):
        run_id = str(uuid.uuid4())
        run_key = str(uuid.uuid4())
        RunStore().create_or_get_run(
            run_id=run_id,
            project_id=project_id,
            requested_indicator_id=indicator_id,
            run_key=run_key,
            allow_duplicate=True,
            context=run_context,
        )
        return MagicMock(
            run_id=run_id,
            jobs={indicator_id: "job-1"},
            target_job_id="job-1",
        )

    with (
        patch(
            "ghsci.api.services.indicators_service.IndicatorsService.get_indicator_schema",
            new=AsyncMock(return_value=dummy_schema),
        ),
        patch("ghsci.api.routes.indicators.IndicatorJobOrchestrator") as MockOrch,
    ):
        mock_orch = AsyncMock()
        mock_orch.submit_run.side_effect = _submit_run_side_effect
        MockOrch.return_value = mock_orch

        # Submit run (should snapshot v1)
        request_data = {
            "parameters": {},
            "layers": {"test_layer": {"source_type": "file", "path": "/path/to/file"}},
            "allow_duplicate": True,
        }
        r1 = client.post("/api/v1/indicators/test_indicator/run", json=request_data)
        assert r1.status_code == 202
        run_id_1 = r1.json()["run_id"]
        ctx1 = RunStore().get_run_context(run_id_1)
        assert ctx1["project_id"] == project_id
        assert ctx1["project_name"] == project_name
        assert ctx1["user_config"]["crs"] == "EPSG:4326"
        assert ctx1["config_hash"] == stable_json_sha256(ctx1["user_config"])

        # Update settings to v2 via API (must affect subsequent runs)
        upd = client.put(
            "/api/v1/settings",
            json={
                "crs": "EPSG:3857",
                "region": {
                    "type": "bounds",
                    "name": "alpha",
                    "bounds": [0, 0, 1, 1],
                    "crs": "EPSG:4326",
                },
            },
        )
        assert upd.status_code == 200
        body = upd.json()
        assert body["config"]["crs"] == "EPSG:3857"
        assert body["config_hash"] == stable_json_sha256(body["config"])

        # Submit run again (should snapshot v2)
        r2 = client.post("/api/v1/indicators/test_indicator/run", json=request_data)
        assert r2.status_code == 202
        run_id_2 = r2.json()["run_id"]
        ctx2 = RunStore().get_run_context(run_id_2)
        assert ctx2["user_config"]["crs"] == "EPSG:3857"
        assert ctx2["config_hash"] == stable_json_sha256(ctx2["user_config"])
        assert ctx2["config_hash"] != ctx1["config_hash"]

        # Old run remains unchanged (determinism)
        ctx1_again = RunStore().get_run_context(run_id_1)
        assert ctx1_again["user_config"]["crs"] == "EPSG:4326"
