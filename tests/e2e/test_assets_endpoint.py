"""Tier 5 — ``GET /api/v1/projects/{id}/assets`` (the Data-page inventory).

The recording path (loader runner → ``catalog.file_asset``) is covered by
the runner unit tests + the real-chain integration test; here the rows are
seeded directly and the endpoint's join (citation block), zone filter, and
guards are exercised over HTTP.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import IngestionRunId, ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend
from tests._support.duckdb_backend import duckdb_backend


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(create_app(backend))


def _seed_project(backend: GlobalBackend, pid: str) -> None:
    backend.project_config.save_draft(
        ProjectId(UUID(pid)),
        name="Mini",
        codename="mini",
        config={"name": "Mini", "codename": "mini"},
    )


def _seed_assets(backend: GlobalBackend, pid: str) -> dict[str, str]:
    pb = backend.open_project_backend(ProjectId(UUID(pid)))
    src = pb.source_catalog.register_or_get_source(
        slot_name="population",
        provider="worldpop",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid",
        upstream_version="R2025A",
        preset_id=None,
        citation={
            "title": "WorldPop 100m",
            "attribution": "WorldPop",
            "license": "CC-BY-4.0",
            "citations": ["WorldPop"],
        },
    )
    run_id = IngestionRunId(uuid4())
    raw = pb.file_asset.register_file_asset(
        source_id=src.id,
        ingestion_run_id=run_id,
        zone="raw",
        storage_uri="/cache/population/es_2024_clip.tif",
        format="geotiff",
        sha256="ab" * 32,
        size_bytes=12345,
        metadata_json={"original_name": "es_2024_clip.tif"},
    )
    std = pb.file_asset.register_file_asset(
        source_id=src.id,
        ingestion_run_id=run_id,
        zone="standardized",
        storage_uri="/std/es_2024.cog",
        format="cog",
    )
    return {"raw_id": str(raw.id), "std_id": str(std.id)}


@pytest.mark.e2e
def test_assets_listing_joins_citation_and_filters_by_zone(
    client: TestClient,
) -> None:
    pid = str(uuid4())
    backend = client.app.state.backend
    _seed_project(backend, pid)
    ids = _seed_assets(backend, pid)

    raw = client.get(f"/api/v1/projects/{pid}/assets", params={"zone": "raw"})
    assert raw.status_code == 200, raw.text
    items = raw.json()["items"]
    assert [i["id"] for i in items] == [ids["raw_id"]]
    (item,) = items
    assert item["file_name"] == "es_2024_clip.tif"
    assert item["format"] == "geotiff"
    assert item["sha256"] == "ab" * 32
    assert item["size_bytes"] == 12345
    assert item["retrieved_at"]
    # Citation block joined from catalog.data_source.
    assert item["provider"] == "worldpop"
    assert item["title"] == "WorldPop 100m"
    assert item["license"] == "CC-BY-4.0"
    assert item["attribution"] == "WorldPop"
    assert item["source_slot"] == "population"

    everything = client.get(f"/api/v1/projects/{pid}/assets").json()["items"]
    assert {i["id"] for i in everything} == {ids["raw_id"], ids["std_id"]}


@pytest.mark.e2e
def test_assets_listing_dedupes_to_latest_run_per_source(client: TestClient) -> None:
    """Re-applying / 'Refresh sources' records a fresh asset row per source when
    its content-addressed path changes. The inventory must show only the CURRENT
    (latest ingestion run) per source — not the accumulated history."""
    import time

    pid = str(uuid4())
    backend = client.app.state.backend
    _seed_project(backend, pid)
    pb = backend.open_project_backend(ProjectId(UUID(pid)))
    src = pb.source_catalog.register_or_get_source(
        slot_name="population",
        provider="worldpop",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid",
        upstream_version="R2025A",
        preset_id=None,
        citation={
            "title": "WorldPop",
            "attribution": "WorldPop",
            "license": "CC-BY-4.0",
            "citations": ["WorldPop"],
        },
    )
    pb.file_asset.register_file_asset(
        source_id=src.id,
        ingestion_run_id=IngestionRunId(uuid4()),
        zone="raw",
        storage_uri="/cache/population/v1.tif",
        format="geotiff",
    )
    time.sleep(0.01)  # ensure the second run's created_at is strictly later
    new = pb.file_asset.register_file_asset(
        source_id=src.id,
        ingestion_run_id=IngestionRunId(uuid4()),
        zone="raw",
        storage_uri="/cache/population/v2.tif",
        format="geotiff",
    )
    items = client.get(f"/api/v1/projects/{pid}/assets", params={"zone": "raw"}).json()[
        "items"
    ]
    assert [i["id"] for i in items] == [str(new.id)]


@pytest.mark.e2e
def test_assets_listing_empty_project(client: TestClient) -> None:
    pid = str(uuid4())
    _seed_project(client.app.state.backend, pid)
    response = client.get(f"/api/v1/projects/{pid}/assets")
    assert response.status_code == 200
    assert response.json() == {"items": []}


@pytest.mark.e2e
def test_assets_listing_unknown_project_404(client: TestClient) -> None:
    response = client.get(f"/api/v1/projects/{uuid4()}/assets")
    assert response.status_code == 404


@pytest.mark.e2e
def test_assets_listing_readable_unless_subprocess_holds_db(client: TestClient) -> None:
    """A project-DB reader is blocked only while a SUBPROCESS holds the file
    (an ingest), not for any in-flight run: an in-process run shares the API's
    connection (DuckDB MVCC), so reads are served. We model the subprocess via the
    `app.state.workers` registry (keyed by run id) that `project_db_locked` checks."""
    pid = str(uuid4())
    backend = client.app.state.backend
    _seed_project(backend, pid)
    cfg_pid = ProjectId(UUID(pid))
    from ghsci.testing import make_project_config

    snap = backend.project_config.create_snapshot(
        cfg_pid, make_project_config(), source="api", code_version="t"
    )
    run = backend.run.open_run(
        project_id=cfg_pid,
        config_snapshot_id=snap.id,
        kind="data_preparation",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    # No subprocess holds the DB → readable (200), even with a run in flight.
    assert client.get(f"/api/v1/projects/{pid}/assets").status_code == 200
    # A subprocess ingest holds the file cross-process → 409 until it exits.
    client.app.state.worker_supervisor._workers[run.id] = object()  # noqa: SLF001
    blocked = client.get(f"/api/v1/projects/{pid}/assets")
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "pipeline_running"
