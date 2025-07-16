import os
import json
import pytest
from ghsci.spatial.core.datasources.backend.geojson_backend import GeoJSONBackend
from ghsci.spatial.core.datasources.constants import GEOPANDAS

@pytest.fixture
def valid_geojson_file(tmp_path):
    path = tmp_path / "valid.geojson"
    geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [0, 0]},
                "properties": {"name": "Test"}
            }
        ]
    }
    with open(path, "w") as f:
        json.dump(geojson, f)
    return str(path)

@pytest.fixture
def invalid_json_file(tmp_path):
    path = tmp_path / "invalid.json"
    with open(path, "w") as f:
        f.write("not a json")
    return str(path)

@pytest.fixture
def invalid_geojson_file(tmp_path):
    path = tmp_path / "invalid.geojson"
    geojson = {"type": "NotAFeatureCollection"}
    with open(path, "w") as f:
        json.dump(geojson, f)
    return str(path)

def test_valid_geojson_backend(valid_geojson_file):
    backend = GeoJSONBackend({"path": valid_geojson_file})
    gdf = backend.load(resultset=GEOPANDAS)
    assert not gdf.empty
    assert gdf.geometry.iloc[0].x == 0
    assert gdf.geometry.iloc[0].y == 0

def test_invalid_json_raises(invalid_json_file):
    with pytest.raises(ValueError) as e:
        GeoJSONBackend({"path": invalid_json_file})
    assert "Invalid GeoJSON file" in str(e.value)

def test_invalid_geojson_schema_raises(invalid_geojson_file):
    with pytest.raises(ValueError) as e:
        GeoJSONBackend({"path": invalid_geojson_file})
    assert "schema validation failed" in str(e.value) 