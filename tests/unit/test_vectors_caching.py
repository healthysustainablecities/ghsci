import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghsci.api.routes.vectors import router as vectors_router
from ghsci.settings import settings


@pytest.fixture(scope="module")
def client():
    test_app = FastAPI()
    test_app.include_router(vectors_router, prefix="/api/v1")
    return TestClient(test_app)


@pytest.fixture()
def tmp_geojson(tmp_path: Path):
    # Minimal valid GeoJSON FeatureCollection with one point
    data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [0, 0]},
                "properties": {"id": 1},
            }
        ],
    }
    p = tmp_path / "sample.geojson"
    p.write_text(json.dumps(data))
    return p


def test_bounds_etag_and_cache_control(client: TestClient, tmp_geojson: Path):
    # Place file under an allowlisted directory (working_dir)
    target = settings.core.working_dir / "sample.geojson"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(tmp_geojson.read_bytes())

    # First request should return 200 with ETag and Cache-Control
    r1 = client.get("/api/v1/vectors/bounds", params={"path": str(target)})
    assert r1.status_code == 200
    etag = r1.headers.get("etag")
    assert etag
    assert "Cache-Control" in r1.headers

    # Second request with If-None-Match should return 304
    r2 = client.get(
        "/api/v1/vectors/bounds",
        params={"path": str(target)},
        headers={"If-None-Match": etag},
    )
    assert r2.status_code == 304


def test_geojson_etag_and_cache_control(client: TestClient, tmp_geojson: Path):
    target = settings.core.working_dir / "sample.geojson"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(tmp_geojson.read_bytes())

    r1 = client.get(
        "/api/v1/vectors/geojson", params={"path": str(target), "limit": 100}
    )
    assert r1.status_code == 200
    etag = r1.headers.get("etag")
    assert etag
    assert "Cache-Control" in r1.headers

    r2 = client.get(
        "/api/v1/vectors/geojson",
        params={"path": str(target), "limit": 100},
        headers={"If-None-Match": etag},
    )
    assert r2.status_code == 304
