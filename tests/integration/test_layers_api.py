"""Tier 4 — Explore layers HTTP surface (manifest + GeoJSON).

Manifest is exercised over the memory backend (count is backend-agnostic);
the GeoJSON endpoint is exercised over DuckDB (``ST_AsGeoJSON`` is DuckDB-native,
the memory double raises ``NotImplementedError``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.settings import (
    CountryReference,
    CRSReference,
    DeploymentConfig,
    RegionFromBounds,
)
from ghsci.storage.ids import DataSourceId, FeatureTypeId, IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.testing import make_project_config

# VALID unit-square POLYGON((0 0,1 0,1 1,0 1,0 0)) — MVT (ST_AsMVTGeom) validates
# rings, so the self-crossing shared fixture constant can't be used here.
_POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"


def _config() -> Any:
    return make_project_config(
        name="Atlas",
        codename="atlas",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        metric_crs=CRSReference(id="EPSG:32631"),
        target_year=2024,
        country=CountryReference(code="ES"),
    )


def _write(
    *, ftype_id: FeatureTypeId, slug: str, src_id: DataSourceId, ref: str
) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype_id,
        type_slug=slug,
        source_id=src_id,
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=_POLY_WKB_HEX,
        source_record_ref=ref,
        valid_from=datetime.now(UTC),
    )


def _seed_features(backend: Any, project_id: ProjectId) -> None:
    pb = backend.open_project_backend(project_id)
    region_ft = pb.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    ).id
    grid_ft = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    ).id

    def _src(slot: str, role: str) -> DataSourceId:
        return pb.source_catalog.register_or_get_source(
            slot_name=slot,
            provider="custom",
            storage_type="vector",
            integration_role=role,
            loader="region",
            upstream_version="v1",
            preset_id=None,
            citation={
                "title": "Test",
                "attribution": "Test",
                "license": "CC0-1.0",
                "citations": ["Test"],
            },
        ).id

    region_src = _src("region", "region")
    grid_src = _src("population", "population")
    pb.feature.bulk_insert_features(
        [
            _write(
                ftype_id=region_ft, slug="region", src_id=region_src, ref="region_1"
            ),
            _write(ftype_id=grid_ft, slug="grid_cell", src_id=grid_src, ref="cell_1"),
            _write(ftype_id=grid_ft, slug="grid_cell", src_id=grid_src, ref="cell_2"),
        ]
    )


@pytest.mark.integration
def test_layers_manifest_shape_and_etag() -> None:
    from ghsci.storage.memory import MemoryBackend

    backend = MemoryBackend()
    app = create_app(backend)
    pid = ProjectId(uuid4())
    backend.project_config.save_intent(pid, _config())
    _seed_features(backend, pid)
    client = TestClient(app)

    resp = client.get(f"/api/v1/projects/{pid}/layers")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["has_data"] is True
    by_slug = {layer["type_slug"]: layer for layer in body["layers"]}
    assert set(by_slug) == {"region", "grid_cell"}
    assert by_slug["grid_cell"]["transport"] == "geojson"
    assert by_slug["grid_cell"]["count"] == 2
    assert by_slug["grid_cell"]["geojson_url"].endswith("/layers/grid_cell/geojson")

    etag = resp.headers["etag"]
    cached = client.get(
        f"/api/v1/projects/{pid}/layers", headers={"If-None-Match": etag}
    )
    assert cached.status_code == 304


@pytest.mark.integration
def test_layers_manifest_unknown_project_404() -> None:
    from ghsci.storage.memory import MemoryBackend

    client = TestClient(create_app(MemoryBackend()))
    resp = client.get(f"/api/v1/projects/{uuid4()}/layers")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


@pytest.mark.integration
def test_layer_geojson_returns_feature_collection(tmp_path: Path) -> None:
    from ghsci.storage.duckdb import DuckdbBackend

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
        app = create_app(backend)
        pid = ProjectId(uuid4())
        backend.project_config.save_intent(pid, _config())
        _seed_features(backend, pid)
        client = TestClient(app)

        resp = client.get(f"/api/v1/projects/{pid}/layers/grid_cell/geojson")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["type"] == "FeatureCollection"
        assert body["count"] == 2
        assert body["truncated"] is False
        assert len(body["features"]) == 2
        assert body["features"][0]["geometry"]["type"] == "Polygon"

        unknown = client.get(f"/api/v1/projects/{pid}/layers/not_a_layer/geojson")
        assert unknown.status_code == 404
        assert unknown.json()["code"] == "not_found"

        # --- Concurrency regression (a map viewport fires many requests at once;
        # the shared DuckDB connection isn't thread-safe → these reads must each
        # run on a per-call cursor). Without the fix this raises "No open result
        # set" (or segfaults). ---
        from concurrent.futures import ThreadPoolExecutor

        def _manifest() -> int:
            r = client.get(f"/api/v1/projects/{pid}/layers")
            assert r.status_code == 200, r.text
            return r.status_code

        def _geojson() -> int:
            r = client.get(f"/api/v1/projects/{pid}/layers/grid_cell/geojson")
            assert r.status_code == 200, r.text
            return r.status_code

        def _tile() -> int:
            r = client.get(f"/api/v1/projects/{pid}/tiles/grid_cell/0/0/0.mvt")
            assert r.status_code in (200, 204), r.text
            return r.status_code

        ops = [_manifest, _geojson, _tile] * 16  # 48 interleaved concurrent reads
        with ThreadPoolExecutor(max_workers=12) as pool:
            for fut in [pool.submit(op) for op in ops]:
                fut.result()  # re-raises any worker error

        # --- MVT tile endpoint (same backend) ---
        # z0/0/0 covers the whole world → the seeded unit-square cells.
        tile = client.get(f"/api/v1/projects/{pid}/tiles/grid_cell/0/0/0.mvt")
        assert tile.status_code == 200, tile.text
        assert tile.headers["content-type"] == "application/vnd.mapbox-vector-tile"
        assert len(tile.content) > 0
        # A far tile has no features → 204.
        empty = client.get(f"/api/v1/projects/{pid}/tiles/grid_cell/5/0/0.mvt")
        assert empty.status_code == 204
        # Unknown layer → 404 problem+json.
        bad = client.get(f"/api/v1/projects/{pid}/tiles/not_a_layer/0/0/0.mvt")
        assert bad.status_code == 404
        assert bad.json()["code"] == "not_found"
    finally:
        backend.close()
