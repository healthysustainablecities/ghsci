# backend/duckdb_backend.py

import duckdb
import geopandas as gpd
from .base import Backend, register_backend

@register_backend('duckdb')
class DuckDBBackend(Backend):
    def __init__(self, db_path: str, table: str):
        self.conn = duckdb.connect(db_path)
        self.table = table
        self.conn.execute("INSTALL spatial; LOAD spatial;")

    def load(self, bounds=None, tags=None):
        sql = [f"SELECT * FROM {self.table}"]
        if tags:
            sql.append(f"WHERE {tags}")
        if bounds:
            minx, miny, maxx, maxy = bounds
            bbox = f"ST_MakeEnvelope({minx},{miny},{maxx},{maxy})"
            clause = f"{'AND' if tags else 'WHERE'} ST_Intersects(geometry, {bbox})"
            sql.append(clause)
        df = self.conn.execute(" \n".join(sql)).df()
        return gpd.GeoDataFrame.from_wkb(df, crs='EPSG:4326')