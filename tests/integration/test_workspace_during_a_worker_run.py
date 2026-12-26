"""Which layers the workspace lists while a worker phase runs.

Once data preparation publishes, an indicator worker runs for minutes. On
Postgres the API reads the project database beside that worker, so the
workspace keeps listing the layers data preparation just published; before,
the Analysis page cleared them and hid its panel until every indicator was
done. DuckDB holds its file for the worker, so there the layers are withheld
as "updating", and data preparation (which rewrites the rows the layers come
from) withholds them on both engines.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.analysis_state import AnalysisStateService
from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import ProjectId
from tests._support.backends import open_backend
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    open_running_phase,
)
from tests.integration.test_layers_api import (
    _build_generation,
    _config,
    _seed_features,
)

pytestmark = [pytest.mark.integration]


@pytest.mark.parametrize("kind", ["duckdb", "postgres"])
@pytest.mark.parametrize("phase_key", ["indicator_computation", "data_preparation"])
def test_published_layers_stay_listed_only_where_reads_are_safe(
    tmp_path: Path, kind: str, phase_key: str
) -> None:
    with open_backend(kind, tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        app.state.deployment = DeploymentConfig.model_validate(
            {"storage": {"data_dir": str(tmp_path), "backend": kind}}
        )
        project_id = ProjectId(uuid4())
        config = _config()
        record = app.state.control_plane.project_config.save_draft(
            project_id,
            name=config.name,
            codename=config.codename,
            config=config.model_dump(mode="json"),
            create_if_absent=True,
        )
        backend.project_anchor.ensure(record)
        _seed_features(backend, project_id)
        # Published from this very draft, so it reads as current.
        _build_generation(
            backend,
            app.state.control_plane,
            project_id,
            input_fingerprint=AnalysisStateService(backend, app.state.control_plane)
            .compute_fingerprints(config)
            .map_layers,
        )
        phase = open_running_phase(app.state.control_plane, project_id, phase_key)
        # A worker subprocess owns the phase, as the supervisor tracks it.
        app.state.worker_supervisor._workers[UUID(phase.id)] = object()  # noqa: SLF001

        response = TestClient(app).get(f"/api/v1/projects/{project_id}/workspace")

    assert response.status_code == 200, response.text
    assert response.json()["indicator_reads_paused"] == (
        kind == "duckdb" and phase_key == "indicator_computation"
    )
    prepared = response.json()["prepared_layers"]
    if kind == "postgres" and phase_key == "indicator_computation":
        assert prepared["status"] == "available"
        assert "grid_cell" in {layer["type_slug"] for layer in prepared["items"]}
    else:
        assert prepared["status"] == "updating"
        assert prepared["items"] == []
