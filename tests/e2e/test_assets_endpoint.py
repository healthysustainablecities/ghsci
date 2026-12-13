"""Tier 5 — ``GET /api/v1/projects/{id}/assets`` (the Data-page inventory).

The recording path (loader runner → ``catalog.file_asset``) is covered by
the runner unit tests + the real-chain integration test; here the rows are
seeded directly and the endpoint's join (citation block), zone filter, and
guards are exercised over HTTP.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import ConfigSnapshotId, IngestionRunId, ProjectId, RunId
from ghsci.storage.interfaces.backend import GlobalBackend
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import attach_workflow_plane, make_control_plane


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            attach_workflow_plane(
                create_app(backend, control_plane=make_control_plane(tmp_path))
            )
        )


def _seed_project(plane: Any, pid: str) -> None:
    plane.project_config.save_draft(
        ProjectId(UUID(pid)),
        name="Mini",
        codename="mini",
        config={"name": "Mini", "codename": "mini"},
        create_if_absent=True,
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
    _seed_project(client.app.state.control_plane, pid)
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
    _seed_project(client.app.state.control_plane, pid)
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
def test_assets_listing_exposes_source_spatial_and_ingest_blocks(
    client: TestClient,
) -> None:
    """The nested blocks are the difference between a file list and a data
    catalog: where it covers, in what CRS, over which years, how to cite it,
    whether the copy is still good, and whether the ingest actually worked."""
    pid = str(uuid4())
    backend = client.app.state.backend
    _seed_project(client.app.state.control_plane, pid)
    pb = backend.open_project_backend(ProjectId(UUID(pid)))
    src = pb.source_catalog.register_or_get_source(
        slot_name="osm",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader="osm_loader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "OpenStreetMap planet extract (Geofabrik)",
            "attribution": "© OpenStreetMap contributors",
            "license": "ODbL-1.0",
            "citations": ["© OpenStreetMap contributors"],
            "short_name": "OSM Planet",
        },
        coverage={"spatial": "Global", "temporal_from": date(2024, 1, 1)},
        provenance={
            "expected_update_frequency": "weekly",
            "source_url": "https://download.geofabrik.de/",
        },
    )
    run = pb.ingestion_run.start_ingestion_run(
        source_id=src.id,
        orchestrator="test",
        phase_run_id=RunId(uuid4()),
        transformation_step="fetch",
        code_version="abc1234/2.0.0",
        idempotency_key="e2e-blocks",
        source_content_sha256="cd" * 32,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    pb.ingestion_run.complete_ingestion_run(
        run.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    pb.file_asset.register_file_asset(
        source_id=src.id,
        ingestion_run_id=run.id,
        zone="raw",
        storage_uri="/cache/osm/canarias-latest.osm.pbf",
        format="pbf",
        metadata_json={
            "original_name": "canarias-latest.osm.pbf",
            # The OSM auto-fetch loader's own spelling for the AOI footprint.
            "aoi_bbox": [-15.9, 27.9, -15.3, 28.2],
        },
    )

    (item,) = client.get(
        f"/api/v1/projects/{pid}/assets", params={"zone": "raw"}
    ).json()["items"]

    source = item["source"]
    assert source["slot"] == "osm"
    assert source["integration_role"] == "osm"
    assert source["storage_type"] == "vector"
    assert source["loader"] == "osm_loader"
    assert source["short_name"] == "OSM Planet"
    assert source["citations"] == ["© OpenStreetMap contributors"]
    assert source["coverage_spatial"] == "Global"
    assert source["coverage_temporal_from"] == "2024-01-01"
    assert source["expected_update_frequency"] == "weekly"
    assert source["source_url"] == "https://download.geofabrik.de/"
    # Weekly cadence, just fetched, no upstream change recorded.
    assert source["freshness"] == "current"

    assert item["spatial"]["bbox"] == [-15.9, 27.9, -15.3, 28.2]

    ingest = item["ingest"]
    assert ingest["run_id"] == str(run.id)
    assert ingest["status"] == "succeeded"
    assert ingest["completed_at"]
    assert ingest["code_version"] == "abc1234/2.0.0"
    assert ingest["source_content_sha256"] == "cd" * 32
    assert ingest["error"] is None


@pytest.mark.e2e
def test_assets_listing_omits_blocks_it_has_no_data_for(client: TestClient) -> None:
    """An all-null block is worse than an absent one — it reads as "we looked
    and there is nothing" rather than "nothing was recorded"."""
    pid = str(uuid4())
    backend = client.app.state.backend
    _seed_project(client.app.state.control_plane, pid)
    _seed_assets(backend, pid)

    (item,) = client.get(
        f"/api/v1/projects/{pid}/assets", params={"zone": "raw"}
    ).json()["items"]
    assert item["spatial"] is None
    # The seeded run id has no ingestion_run row behind it.
    assert item["ingest"] is None
    assert item["source"] is not None


@pytest.mark.e2e
def test_assets_listing_is_etagged_and_304s(client: TestClient) -> None:
    pid = str(uuid4())
    backend = client.app.state.backend
    _seed_project(client.app.state.control_plane, pid)
    _seed_assets(backend, pid)

    first = client.get(f"/api/v1/projects/{pid}/assets", params={"zone": "raw"})
    assert first.status_code == 200
    etag = first.headers["etag"]
    assert first.headers["cache-control"] == "private, max-age=0, must-revalidate"

    second = client.get(
        f"/api/v1/projects/{pid}/assets",
        params={"zone": "raw"},
        headers={"If-None-Match": etag},
    )
    assert second.status_code == 304
    assert second.content == b""


@pytest.mark.e2e
def test_assets_listing_does_not_fetch_per_row(client: TestClient) -> None:
    """Regression guard for the N+1: the route must resolve sources and runs in
    two batch reads. Breaking the per-row getters proves it — a query count
    would not, since a batched call is still one call."""
    pid = str(uuid4())
    backend = client.app.state.backend
    _seed_project(client.app.state.control_plane, pid)
    _seed_assets(backend, pid)
    pb = backend.open_project_backend(ProjectId(UUID(pid)))

    def _explode(*args: object, **kwargs: object) -> None:
        raise AssertionError("per-row getter called; the N+1 is back")

    pb.source_catalog.get = _explode  # type: ignore[method-assign]
    pb.ingestion_run.get = _explode  # type: ignore[method-assign]

    response = client.get(f"/api/v1/projects/{pid}/assets", params={"zone": "raw"})
    assert response.status_code == 200
    (item,) = response.json()["items"]
    assert item["title"] == "WorldPop 100m"
    assert item["source"]["slot"] == "population"


@pytest.mark.e2e
def test_assets_listing_gives_the_satellite_scenes_read_with_the_raw_files(
    client: TestClient,
) -> None:
    """A scene is read by window and no file is kept: the layer's feature says what
    was read, and it is raw data, as a downloaded file is."""
    from ghsci.storage.interfaces.feature import FeatureWrite

    pid = str(uuid4())
    backend = client.app.state.backend
    _seed_project(client.app.state.control_plane, pid)
    pb = backend.open_project_backend(ProjectId(UUID(pid)))
    source = pb.source_catalog.register_or_get_source(
        slot_name="ndvi_year",
        provider="derived",
        storage_type="raster",
        integration_role="custom",
        loader="ndvi_year",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Sentinel-2 L2A",
            "attribution": "Contains modified Copernicus Sentinel data",
            "license": "Copernicus Sentinel data terms",
            "citations": [],
        },
    )
    feature_type = pb.feature_type.upsert_feature_type(
        type_slug="ndvi_year", name="NDVI, year", geometry_family="polygon"
    )
    pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=feature_type.id,
                type_slug="ndvi_year",
                source_id=source.id,
                ingestion_run_id=IngestionRunId(uuid4()),
                # POLYGON((0 0, 1 0, 1 1, 0 0))
                geometry_wkb_hex=(
                    "0103000000010000000400000000000000000000000000000000000000"
                    "000000000000F03F0000000000000000000000000000F03F000000000000F03F"
                    "00000000000000000000000000000000"
                ),
                source_record_ref="ndvi_year",
                attributes_json={
                    "period": ["2025-01-01", "2026-01-01"],
                    "method": "legacy_ee",
                    "scenes_found": 279,
                    "scenes_with_clear_pixels": 270,
                },
                valid_from=datetime(2026, 12, 7, tzinfo=UTC),
            )
        ]
    )

    for params in ({}, {"zone": "raw"}):
        body = client.get(f"/api/v1/projects/{pid}/assets", params=params).json()
        assert body["items"] == []
        (read,) = body["reads"]
        assert read["layer"] == "ndvi_year"
        # built by Earth Engine: its copy of the scenes, not Earth Search's
        assert read["dataset"] == "Sentinel-2 L2A (harmonized)"
        assert read["provider"] == "ESA Copernicus, through Google Earth Engine"
        assert (read["period_from"], read["period_to"]) == ("2025-01-01", "2025-12-31")
        assert read["scenes_found"] == 279
        # the run is not found: the page shows the read without it
        assert read["ingest"] is None
    served = client.get(f"/api/v1/projects/{pid}/assets", params={"zone": "serving"})
    assert served.json()["reads"] == []


@pytest.mark.e2e
def test_assets_listing_empty_project(client: TestClient) -> None:
    pid = str(uuid4())
    _seed_project(client.app.state.control_plane, pid)
    response = client.get(f"/api/v1/projects/{pid}/assets")
    assert response.status_code == 200
    assert response.json() == {"items": [], "reads": []}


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
    _seed_project(client.app.state.control_plane, pid)
    cfg_pid = ProjectId(UUID(pid))
    from tests._support.workflow_plane import open_running_data_preparation

    phase = open_running_data_preparation(client.app.state.control_plane, cfg_pid)
    # No subprocess holds the DB → readable (200), even with a phase in flight.
    assert client.get(f"/api/v1/projects/{pid}/assets").status_code == 200
    # A subprocess ingest holds the file cross-process → 409 until it exits.
    client.app.state.worker_supervisor._workers[UUID(phase.id)] = object()  # noqa: SLF001
    blocked = client.get(f"/api/v1/projects/{pid}/assets")
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "pipeline_running"
