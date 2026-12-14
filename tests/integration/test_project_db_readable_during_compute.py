"""Tier 4 — project-DB reads stay served during an in-process compute (real DuckDB).

The Explore map blanked while indicators computed because the compute ran in a
subprocess holding the per-project DuckDB read-write — DuckDB blocks any
cross-process open, so every project-DB read 409'd for the whole (~minutes) run.
The fix composes DuckDB's two documented patterns: indicator/report computes run
**in-process** (the API stays the single owner; MVCC serves reads concurrently),
and only an **ingest subprocess** (apply) holds the file cross-process.

Sibling e2e tests prove the guard *logic* (``project_db_locked`` →
200-vs-409). This exercises the same guards against a **real ``DuckdbBackend``**
over HTTP — crucially the DuckDB-native geojson read path the map depends on
(``ST_AsGeoJSON``) — proving the actual read
endpoints serve 200 when no subprocess holds the file and 409 only when one does.

The subprocess is modelled exactly as production tracks it: an in-flight apply
run whose id is registered in ``app.state.workers`` (what ``project_db_locked``
checks). An in-process compute is in flight but has no worker entry → reads served.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.settings import (
    CountryReference,
    CRSReference,
    DeploymentConfig,
    RegionFromBounds,
)
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.workflow_plane import make_control_plane

_NOW = datetime.now(UTC)
# WKB POLYGON((0 0,1 0,1 1,0 1,0 0)) in EPSG:4326 (region + grid_cell are canonical 4326).
_BOX_WKB = (
    "01030000000100000005000000"
    "00000000000000000000000000000000"
    "000000000000F03F0000000000000000"
    "000000000000F03F000000000000F03F"
    "0000000000000000000000000000F03F"
    "00000000000000000000000000000000"
)


@pytest.fixture
def duckdb_backend(tmp_path: Path) -> Iterator[DuckdbBackend]:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    backend = DuckdbBackend(deployment)
    try:
        yield backend
    finally:
        backend.close()


def _config() -> Any:
    return make_project_config(
        name="Atlas",
        codename="atlas",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        metric_crs=CRSReference(id="EPSG:32631"),
        target_year=2024,
        country=CountryReference(code="ES"),
    )


def _seed_built_project(backend: DuckdbBackend, plane: Any, pid: ProjectId) -> None:
    """A project with a region + grid_cell feature (geometry) — the minimum the
    map read paths (region bbox, grid_cell geojson) need to return 200."""
    seed_project(plane.project_config, pid, _config())
    pb = backend.open_project_backend(pid)
    region_ft = pb.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    grid_ft = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
        parent_type_slug="region",
    )
    src = pb.source_catalog.register_or_get_source(
        slot_name="population",
        provider="synthetic",
        storage_type="vector",
        integration_role="population",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "T",
            "attribution": "T",
            "license": "CC0-1.0",
            "citations": ["T"],
        },
    )
    run = pb.ingestion_run.start_ingestion_run(
        source_id=src.id,
        orchestrator="test",
        phase_run_id=RunId(uuid4()),
        transformation_step="derive",
        code_version="v1",
        idempotency_key=f"readable_{uuid4()}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_ft.id,
                type_slug="region",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_BOX_WKB,
                source_record_ref=REGION_SOURCE_RECORD_REF,
                valid_from=_NOW,
            ),
            FeatureWrite(
                feature_type_id=grid_ft.id,
                type_slug="grid_cell",
                source_id=src.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_BOX_WKB,
                source_record_ref="cell_0",
                valid_from=_NOW,
            ),
        ]
    )


def _open_running_data_preparation(plane: Any, pid: ProjectId) -> Any:
    """A running workflow with a running data-preparation phase — what
    ``executing_phase`` finds; registering the PHASE id with the supervisor is
    what flips ``project_db_locked`` to True."""
    from datetime import UTC, datetime
    from uuid import uuid4 as _uuid4

    from ghsci.storage.interfaces.workflow import PhaseRunRow, WorkflowRunRow

    now = datetime.now(UTC)
    plane.project_config.save_draft(
        pid, name="x", codename="x", config={}, create_if_absent=True
    )
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(_uuid4()),
            project_id=str(pid),
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase="data_preparation",
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="running",
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="t",
            code_version="t",
            trace_context=None,
            created_at=now,
        )
    )
    phase = PhaseRunRow(
        id=str(_uuid4()),
        workflow_run_id=workflow.id,
        phase_key="data_preparation",
        phase_version=1,
        position=100,
        status="running",
        created_at=now,
    )
    plane.workflow.create_phases([phase])
    return phase


@pytest.mark.integration
def test_project_db_reads_served_in_process_blocked_by_subprocess(
    duckdb_backend: DuckdbBackend, tmp_path: Path
) -> None:
    from tests._support.workflow_plane import attach_workflow_plane

    app = attach_workflow_plane(
        create_app(duckdb_backend, control_plane=make_control_plane(tmp_path))
    )
    pid = ProjectId(uuid4())
    _seed_built_project(duckdb_backend, app.state.control_plane, pid)
    client = TestClient(app)
    base = f"/api/v1/projects/{pid}"

    # --- No subprocess holds the DB (idle OR an in-process compute): every read
    # path the map depends on is served from the real DuckDB. This is the steady
    # state under which an in-process indicator compute runs — reads via MVCC. ---
    region = client.get(f"{base}/region")
    assert region.status_code == 200, region.text
    assert region.json()["bbox"] == [0.0, 0.0, 1.0, 1.0]

    # The DuckDB-native geojson path (ST_AsGeoJSON) the Explore map renders.
    geojson = client.get(f"{base}/layers/grid_cell/geojson")
    assert geojson.status_code == 200, geojson.text
    assert geojson.json()["type"] == "FeatureCollection"
    assert len(geojson.json()["features"]) == 1

    # The indicator catalog (from the registry — never touches the project DB).
    indicators = client.get(f"{base}/indicators")
    assert indicators.status_code == 200, indicators.text
    assert indicators.json()["items"]

    # The layers manifest (materialised in the GLOBAL DB — readable always).
    manifest = client.get(f"{base}/layers")
    assert manifest.status_code == 200, manifest.text

    # --- A subprocess apply now holds the file read-write (in-flight run + worker
    # entry). Project-DB reads must 409 (DuckDB blocks the cross-process open). ---
    from uuid import UUID as _UUID

    phase = _open_running_data_preparation(app.state.control_plane, pid)
    # Simulate a tracked subprocess worker (the WorkerSupervisor's map is what
    # project_db_locked checks); a placeholder entry is enough — is_tracked only
    # tests membership.
    app.state.worker_supervisor._workers[_UUID(phase.id)] = object()  # noqa: SLF001

    blocked_region = client.get(f"{base}/region")
    assert blocked_region.status_code == 409, blocked_region.text
    assert blocked_region.json()["code"] == "pipeline_running"

    blocked_geojson = client.get(f"{base}/layers/grid_cell/geojson")
    assert blocked_geojson.status_code == 409
    assert blocked_geojson.json()["code"] == "pipeline_running"

    # …but the registry-backed catalog and the global-DB manifest stay readable:
    # those never open the locked per-project file, so the UI is never left blind.
    assert client.get(f"{base}/indicators").status_code == 200
    assert client.get(f"{base}/layers").status_code == 200

    # --- Subprocess exits (mutex handoff back to the API): reads served again. ---
    del app.state.worker_supervisor._workers[_UUID(phase.id)]  # noqa: SLF001
    assert client.get(f"{base}/region").status_code == 200
    assert client.get(f"{base}/layers/grid_cell/geojson").status_code == 200
