import sys
from pathlib import Path
import pytest
import os
import duckdb
import geopandas as gpd
from shapely.geometry import Point
import requests
import json
import pandas as pd

# Add the src directory to sys.path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

@pytest.fixture(scope="session")
def geojson_file(tmp_path_factory):
    """Create and return a minimal GeoJSON file path."""
    tmp_dir = tmp_path_factory.mktemp("geojson")
    vector_path = tmp_dir / "test_vector.geojson"
    geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [7.42, 43.73]},
                "properties": {"name": "Test Point"}
            }
        ]
    }
    with open(vector_path, "w") as f:
        json.dump(geojson, f)
    return str(vector_path)

@pytest.fixture(scope="session")
def pbf_file(tmp_path_factory):
    """Download and return a minimal OSM PBF file path."""
    tmp_dir = tmp_path_factory.mktemp("pbf")
    pbf_path = tmp_dir / "test.osm.pbf"
    if not pbf_path.exists():
        url = "https://download.geofabrik.de/europe/monaco-latest.osm.pbf"
        r = requests.get(url)
        pbf_path.write_bytes(r.content)
    return str(pbf_path)

@pytest.fixture(scope="session")
def duckdb_file(tmp_path_factory):
    """
    Create and return a DuckDB file with a spatial table and GeoArrow extensions registered.
    The table contains a single test point.
    """
    tmp_dir = tmp_path_factory.mktemp("duckdb")
    db_url = tmp_dir / "test_duckdb.db"

    # Create a GeoDataFrame with a test point
    gdf = gpd.GeoDataFrame({'name': ['Test Point']}, geometry=[Point(7.42, 43.73)], crs='EPSG:4326')
    # Convert geometry to WKB for DuckDB compatibility
    df = pd.DataFrame({'name': gdf['name'], 'geometry_wkb': gdf.geometry.apply(lambda geom: geom.wkb)})

    with duckdb.connect(str(db_url)) as con:
        con.execute("INSTALL spatial; LOAD spatial;")
        con.execute("CALL register_geoarrow_extensions()")
        con.register('df', df)
        
        con.execute("CREATE TABLE test_table AS SELECT * FROM df")
        con.execute("ALTER TABLE test_table ADD COLUMN geometry GEOMETRY;")
        con.execute("UPDATE test_table SET geometry = ST_GeomFromWKB(geometry_wkb);")
        con.execute("ALTER TABLE test_table DROP COLUMN geometry_wkb;")

    return {'duckdb_url': str(db_url), 'duckdb_table': 'test_table'}


