import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from fastapi import FastAPI
from fastapi.testclient import TestClient
from shapely.geometry import Point, box

from ghsci.api.routes.vectors import router as vectors_router
from ghsci.settings import settings


def write_geo_parquet_with_bbox(path: Path, gdf: gpd.GeoDataFrame):
    # Compute bbox columns in the source CRS (assume WGS84 for test)
    gdf = gdf.set_crs("EPSG:4326")
    b = gdf.bounds
    df = pd.DataFrame(
        {
            "minx": b.minx,
            "miny": b.miny,
            "maxx": b.maxx,
            "maxy": b.maxy,
        }
    )
    # Encode geometry as WKB for parquet
    df["geometry"] = gdf.geometry.apply(lambda g: g.wkb)

    # Build Arrow Table
    table = pa.Table.from_pandas(df)

    # Minimal GeoParquet metadata per spec
    geo_meta = {
        "version": "1.0.0",
        "primary_column": "geometry",
        "columns": {
            "geometry": {
                "encoding": "WKB",
                "geometry_types": ["Point"],
                "crs": "EPSG:4326",
            }
        },
    }
    metadata = {b"geo": json.dumps(geo_meta).encode("utf-8")}
    # Merge metadata into existing
    if table.schema.metadata:
        md = dict(table.schema.metadata)
        md.update(metadata)
        metadata = md
    # Update table metadata
    table = table.replace_schema_metadata(metadata)
    pq.write_table(table, path, compression="snappy")


def test_geojson_duckdb_bbox_fastpath(tmp_path: Path):
    # Create a simple dataset with two points far apart
    gdf = gpd.GeoDataFrame(
        {"id": [1, 2]}, geometry=[Point(0, 0), Point(50, 50)], crs="EPSG:4326"
    )
    p = tmp_path / "pts.parquet"
    write_geo_parquet_with_bbox(p, gdf)

    # Place under allowlisted working_dir
    target = settings.core.working_dir / "pts.parquet"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(p.read_bytes())

    app = FastAPI()
    app.include_router(vectors_router, prefix="/api/v1")
    client = TestClient(app)

    # Query bbox around (0,0) only; should return 1 feature
    r = client.get(
        "/api/v1/vectors/geojson",
        params={
            "path": str(target),
            "west": -1,
            "south": -1,
            "east": 1,
            "north": 1,
            "limit": 100,
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["type"] == "FeatureCollection"
    assert len(data["features"]) == 1
