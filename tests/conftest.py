import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient


@pytest.fixture(scope="session", autouse=True)
def test_env(tmp_path_factory):
    root = tmp_path_factory.mktemp("ghsci_test")

    projects_root = root / "projects"
    db_dir = root / "db"
    logs_dir = root / "logs"
    cache_dir = root / "cache"
    data_dir = root / "data"
    osm_dir = data_dir / "osm"
    population_dir = data_dir / "population"
    working_dir = root / "working"

    for d in [
        projects_root,
        db_dir,
        logs_dir,
        cache_dir,
        data_dir,
        osm_dir,
        population_dir,
        working_dir,
    ]:
        d.mkdir(parents=True, exist_ok=True)

    db_path = db_dir / "orchestrator.duckdb"

    old_env = os.environ.copy()
    os.environ.update(
        {
            "PROJECTS_ROOT": str(projects_root),
            "DB_URL": str(db_path),
            "LOGS_DIR": str(logs_dir),
            "CACHE_DIR": str(cache_dir),
            "DATA_DIR": str(data_dir),
            "OSM_DIR": str(osm_dir),
            "POPULATION_DIR": str(population_dir),
            "WORKING_DIR": str(working_dir),
            "GHSCI_INIT_EXAMPLE": "false",
        }
    )

    # Reset settings caches and DB connections after env setup.
    import ghsci.settings.loader as loader
    from ghsci.db.conn import db_manager
    from ghsci.settings.state import reload_settings

    loader._core = None
    loader._project_name_cache.clear()
    db_manager.close()
    reload_settings()

    yield {
        "root": root,
        "projects_root": projects_root,
        "db_path": db_path,
        "logs_dir": logs_dir,
        "cache_dir": cache_dir,
        "data_dir": data_dir,
    }

    # Cleanup and restore environment.
    db_manager.close()
    os.environ.clear()
    os.environ.update(old_env)


@pytest.fixture()
def app():
    from ghsci.api.server import app as fastapi_app

    return fastapi_app


@pytest.fixture()
def client(app):
    with TestClient(app) as client:
        yield client


@pytest_asyncio.fixture()
async def async_client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture()
def minimal_config() -> Dict:
    return {
        "region": {
            "type": "bounds",
            "name": "test-region",
            "bounds": [0.0, 0.0, 1.0, 1.0],
            "crs": "EPSG:4326",
        },
        "osm": {"type": "service", "service_url": "overpass"},
        "population": {
            "type": "service",
            "service_url": "ghspop",
            "year": 2020,
            "resolution": "3ss",
        },
        "network": {"type": "service", "service_url": "osmnx"},
        "pois": {"type": "file", "file": "data/pois/osm_destination_definitions.csv"},
    }


@pytest.fixture()
def create_project_payload(minimal_config):
    import uuid

    return {
        "name": f"test_project_{uuid.uuid4().hex[:8]}",
        "description": "Test project",
        "indicators": [],
        "tags": [],
        "metadata": {},
        "parameters": {},
        "config": minimal_config,
    }


@pytest.fixture()
def create_project(client, create_project_payload):
    resp = client.post("/api/v1/projects", json=create_project_payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.fixture()
def select_project(client, create_project):
    name = create_project["name"]
    resp = client.post(f"/api/v1/projects/{name}/select")
    assert resp.status_code == 204, resp.text
    return name


@pytest.fixture()
def clear_active_project():
    from ghsci.settings.loader import set_active_project
    from ghsci.settings.state import reload_settings

    set_active_project(None)
    reload_settings()


def _run_async(coro):
    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        raise RuntimeError("Cannot run async helper inside a running event loop")
    return asyncio.run(coro)


def poll_until(
    predicate, *, timeout_seconds: float = 5.0, interval_seconds: float = 0.2
):
    import time

    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval_seconds)
    return False


@pytest.fixture()
def job_factory(select_project):
    import uuid

    from ghsci.api.models import DataType, JobResponse, OutputArtifact
    from ghsci.api.services.jobs_store import JobStore
    from ghsci.api.utils.job_utils import compute_job_param_hash
    from ghsci.settings.loader import get_active_project, get_output_dir

    def _create_job(
        *,
        indicator_id: str = "test_indicator",
        status: str = "queued",
        outputs: list[OutputArtifact] | None = None,
    ) -> str:
        project_id = get_active_project()
        assert project_id, "Active project must be set before creating jobs"

        job_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        context = {"project_id": project_id}
        param_hash = compute_job_param_hash(indicator_id, {}, {}, context=context)

        job = JobResponse(
            id=job_id,
            indicator_id=indicator_id,
            param_hash=param_hash,
            status="queued",
            project_id=project_id,
            createdAt=now,
            startedAt=None,
            finishedAt=None,
            error=None,
            outputs=[],
            progress=0.0,
            context=context,
        )

        store = JobStore()
        _run_async(store.create_job(job))

        if status != "queued":
            job.status = status
            job.startedAt = now
            job.finishedAt = now
            job.outputs = outputs or []
            _run_async(store.update_job(job))

        return job_id

    def _create_output_file(
        *,
        name: str = "result.txt",
        content: str = "ok",
    ) -> str:
        output_dir = get_output_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / name
        path.write_text(content)
        return str(path)

    def _create_completed_job_with_output(
        *,
        indicator_id: str = "test_indicator",
        kind: DataType = DataType.VECTOR,
        ext: str = "txt",
        format: str = "txt",
    ) -> str:
        path = _create_output_file(name=f"output_{indicator_id}.{ext}")
        outputs = [
            OutputArtifact(
                kind=kind,
                format=format,
                ext=ext,
                path=path,
                mime=None,
                metadata={},
            )
        ]
        return _create_job(
            indicator_id=indicator_id, status="completed", outputs=outputs
        )

    return {
        "create_job": _create_job,
        "create_completed_job_with_output": _create_completed_job_with_output,
    }


@pytest.fixture()
def db_reset():
    from ghsci.db.conn import execute_read, execute_write

    try:
        df = execute_read("SELECT table_name FROM information_schema.tables")
        tables = set(df["table_name"]) if hasattr(df, "__getitem__") else set()
    except Exception:
        tables = set()

    for table in ["job_logs", "jobs", "tasks", "runs", "artifacts", "projects"]:
        if table in tables:
            execute_write(f"DELETE FROM {table}")


@pytest.fixture()
def active_project(create_project, select_project):
    return select_project


@pytest.fixture()
def cleanup_outputs():
    yield
    try:
        from ghsci.settings.loader import get_output_dir

        output_dir = get_output_dir()
        if output_dir.exists():
            for child in output_dir.iterdir():
                if child.is_file():
                    child.unlink()
                elif child.is_dir():
                    import shutil

                    shutil.rmtree(child, ignore_errors=True)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def cleanup_outputs_integration(request):
    yield
    if "integration" not in request.keywords:
        return
    try:
        from ghsci.settings.loader import get_output_dir

        output_dir = get_output_dir()
        if output_dir.exists():
            for child in output_dir.iterdir():
                if child.is_file():
                    child.unlink()
                elif child.is_dir():
                    import shutil

                    shutil.rmtree(child, ignore_errors=True)
    except Exception:
        pass


@pytest.fixture()
def indicator_without_inputs(client, select_project):
    # Pin a known built-in indicator for deterministic tests.
    return "example_duckdb_pois_count"


@pytest.fixture()
def vector_geojson_path(active_project, cleanup_outputs):
    from ghsci.settings.loader import get_output_dir

    output_dir = get_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "sample_points.geojson"
    data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [0.0, 0.0]},
                "properties": {"id": 1},
            }
        ],
    }
    path.write_text(json.dumps(data))
    return str(path)


@pytest.fixture()
def raster_tif_path(active_project, cleanup_outputs):
    try:
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin
    except Exception:
        pytest.skip("rasterio not available for raster fixture")

    from ghsci.settings.loader import get_output_dir

    output_dir = get_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "sample_raster.tif"
    data = np.array([[1, 2], [3, 4]], dtype="uint8")
    transform = from_origin(0, 2, 1, 1)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=data.shape[0],
        width=data.shape[1],
        count=1,
        dtype=data.dtype,
        crs="EPSG:4326",
        transform=transform,
    ) as dst:
        dst.write(data, 1)
    return str(path)


@pytest.fixture()
def vector_parquet_path(active_project, cleanup_outputs):
    try:
        import geopandas as gpd
        from shapely.geometry import Point
    except Exception:
        pytest.skip("geopandas/shapely not available for parquet fixture")

    from ghsci.settings.loader import get_output_dir

    output_dir = get_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "sample_points.parquet"
    gdf = gpd.GeoDataFrame(
        {"id": [1], "value": [10]},
        geometry=[Point(0.0, 0.0)],
        crs="EPSG:4326",
    )
    gdf.to_parquet(path)
    return str(path)
