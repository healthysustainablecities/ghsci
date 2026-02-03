import pytest


@pytest.mark.integration
@pytest.mark.performance
def test_mvt_features_with_parquet(client, vector_parquet_path):
    resp = client.get(
        "/api/v1/mvt/features",
        params={"path": vector_parquet_path, "limit": 10, "offset": 0},
    )
    assert resp.status_code == 200
    # GeoJSON is default output
    data = resp.json()
    assert data.get("type") == "FeatureCollection"
