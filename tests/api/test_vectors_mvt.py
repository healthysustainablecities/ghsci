import pytest


@pytest.mark.integration
def test_vectors_metadata_invalid_path(client):
    resp = client.get("/api/v1/vectors/metadata", params={"path": "missing.geojson"})
    assert resp.status_code in (400, 404, 403, 422)


@pytest.mark.integration
def test_vectors_geojson_invalid_path(client):
    resp = client.get("/api/v1/vectors/geojson", params={"path": "missing.geojson"})
    assert resp.status_code in (400, 404, 403, 422)


@pytest.mark.integration
def test_vectors_bounds_invalid_path(client):
    resp = client.get("/api/v1/vectors/bounds", params={"path": "missing.geojson"})
    assert resp.status_code in (400, 404, 403, 422)


@pytest.mark.integration
def test_vectors_tile_invalid_path(client):
    resp = client.get(
        "/api/v1/vectors/tiles/0/0/0.mvt", params={"path": "missing.geojson"}
    )
    assert resp.status_code in (400, 404, 403, 422)


@pytest.mark.integration
def test_vectors_tilejson_invalid_path(client):
    resp = client.get(
        "/api/v1/vectors/tilejson.json", params={"path": "missing.geojson"}
    )
    assert resp.status_code in (400, 404, 403, 422)


@pytest.mark.integration
def test_mvt_tile_invalid_path(client):
    resp = client.get("/api/v1/mvt/tiles/0/0/0.mvt", params={"path": "missing.parquet"})
    assert resp.status_code in (200, 400, 404, 500)


@pytest.mark.integration
def test_mvt_features_invalid_path(client):
    resp = client.get("/api/v1/mvt/features", params={"path": "missing.parquet"})
    assert resp.status_code in (400, 404, 500)


@pytest.mark.integration
def test_mvt_metadata_invalid_path(client):
    resp = client.get("/api/v1/mvt/metadata", params={"path": "missing.parquet"})
    assert resp.status_code in (400, 404, 500)


@pytest.mark.integration
def test_mvt_health(client):
    resp = client.get("/api/v1/mvt/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("status") in ("healthy", "degraded", "unhealthy")


@pytest.mark.integration
def test_mvt_tile_with_parquet(client, vector_parquet_path):
    resp = client.get(
        "/api/v1/mvt/tiles/0/0/0.mvt",
        params={"path": vector_parquet_path},
    )
    assert resp.status_code == 200
    assert resp.content


@pytest.mark.integration
def test_vectors_metadata_with_parquet(client, vector_parquet_path):
    resp = client.get("/api/v1/vectors/metadata", params={"path": vector_parquet_path})
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("type") == "vector"


@pytest.mark.integration
def test_vectors_geojson_with_geojson(client, vector_geojson_path):
    resp = client.get("/api/v1/vectors/geojson", params={"path": vector_geojson_path})
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("type") == "FeatureCollection"


@pytest.mark.integration
@pytest.mark.performance
def test_vectors_parquet_geojson_metadata_bbox(client, vector_parquet_path):
    geojson_resp = client.get(
        "/api/v1/vectors/geojson",
        params={
            "path": vector_parquet_path,
            "west": -1,
            "south": -1,
            "east": 1,
            "north": 1,
        },
    )
    assert geojson_resp.status_code == 200
    geojson = geojson_resp.json()
    assert geojson.get("type") == "FeatureCollection"

    metadata_resp = client.get(
        "/api/v1/vectors/metadata",
        params={"path": vector_parquet_path},
    )
    assert metadata_resp.status_code == 200
    metadata = metadata_resp.json()
    assert metadata.get("type") == "vector"


@pytest.mark.integration
def test_vectors_tile_with_parquet(client, vector_parquet_path):
    resp = client.get(
        "/api/v1/vectors/tiles/0/0/0.mvt",
        params={"path": vector_parquet_path},
    )
    assert resp.status_code == 200
    assert resp.content
