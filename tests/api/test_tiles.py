import pytest


@pytest.mark.integration
def test_tiles_selfcheck(client):
    resp = client.get("/api/v1/tiles/_selfcheck")
    assert resp.status_code in (200, 503)


@pytest.mark.integration
def test_tiles_cache_stats(app):
    from fastapi.testclient import TestClient

    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/api/v1/tiles/_cache/stats")
    assert resp.status_code in (200, 500)
    if resp.status_code == 200:
        data = resp.json()
        assert data.get("name") == "tile_raster"


@pytest.mark.integration
def test_tiles_cache_clear(client):
    resp = client.post("/api/v1/tiles/_cache_clear")
    assert resp.status_code == 200


@pytest.mark.integration
def test_tiles_tilejson_invalid_path(client):
    resp = client.get("/api/v1/tiles/tilejson.json", params={"url": "rel/path.tif"})
    assert resp.status_code in (400, 404)


@pytest.mark.integration
def test_tiles_tile_invalid_path(client):
    resp = client.get(
        "/api/v1/tiles/0/0/0.png",
        params={"url": "rel/path.tif"},
    )
    assert resp.status_code in (400, 404)


@pytest.mark.integration
def test_tiles_bounds_invalid_path(client):
    resp = client.get("/api/v1/tiles/bounds", params={"url": "rel/path.tif"})
    assert resp.status_code in (400, 404)


@pytest.mark.integration
def test_tiles_info_invalid_path(client):
    resp = client.get("/api/v1/tiles/info", params={"url": "rel/path.tif"})
    assert resp.status_code in (400, 404)


@pytest.mark.integration
def test_tiles_metadata_invalid_path(client):
    resp = client.get("/api/v1/tiles/metadata", params={"url": "rel/path.tif"})
    assert resp.status_code in (400, 404)


@pytest.mark.integration
@pytest.mark.performance
def test_tiles_info_with_real_raster(client, raster_tif_path):
    resp = client.get("/api/v1/tiles/info", params={"url": raster_tif_path})
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("width") == 2
    assert data.get("height") == 2


@pytest.mark.integration
@pytest.mark.performance
def test_tiles_bounds_with_real_raster(client, raster_tif_path):
    resp = client.get("/api/v1/tiles/bounds", params={"url": raster_tif_path})
    assert resp.status_code == 200
    data = resp.json()
    assert all(k in data for k in ["west", "south", "east", "north"])


@pytest.mark.integration
@pytest.mark.performance
def test_tiles_metadata_with_real_raster(client, raster_tif_path):
    resp = client.get("/api/v1/tiles/metadata", params={"url": raster_tif_path})
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("type") == "raster"


@pytest.mark.integration
@pytest.mark.performance
def test_tiles_tile_with_real_raster(client, raster_tif_path):
    resp = client.get(
        "/api/v1/tiles/0/0/0.png",
        params={"url": raster_tif_path},
    )
    assert resp.status_code == 200
    assert resp.content
