from __future__ import annotations

from pathlib import Path

import duckdb
import geopandas as gpd
import pytest
from shapely.geometry import Point

from ghsci.api.models import DataType, LayerSource, LayerSourceType, LayerSpec
from ghsci.spatial.indicators.context import DuckDBSession
from ghsci.spatial.indicators.db_query import compile_structured_select
from ghsci.spatial.indicators.layer_handle import LayerHandle


def test_compile_structured_select_parameterized():
    q = {
        "schema": "public",
        "table": "t",
        "filters": {"a": 1, "b": [2, 3], "c": True, "d": False},
        "limit": 10,
        "offset": 5,
        "order_by": "a",
        "direction": "DESC",
    }

    compiled = compile_structured_select(q)

    assert 'FROM "public"."t"' in compiled.sql
    assert 'a" = ?' in compiled.sql or '"a" = ?' in compiled.sql
    assert "IN (?,?)" in compiled.sql
    assert compiled.params[:3] == [1, 2, 3]


def test_compile_structured_select_rejects_bad_identifier():
    # Bad identifiers should be rejected before reaching DuckDB; the exact
    # exception type is an internal detail of the query compiler.
    from ghsci.spatial.indicators.exceptions import QueryCompilationError

    with pytest.raises((ValueError, QueryCompilationError)):
        compile_structured_select({"schema": "public", "table": "bad-name"})


def test_duckdb_session_layer_relation_is_idempotent(tmp_path: Path):
    gdf = gpd.GeoDataFrame(
        {"id": [1, 2]}, geometry=[Point(0, 0), Point(1, 1)], crs="EPSG:4326"
    )
    p = tmp_path / "pts.parquet"
    gdf.to_parquet(p)

    src = LayerSource(source_type=LayerSourceType.FILE, path=str(p))
    spec = LayerSpec(name="pois", data_type=DataType.VECTOR, crs="EPSG:4326")

    # The handle loader should not matter for relation creation in the parquet fast path
    handle = LayerHandle(name="pois", spec=spec, source=src, _loader=lambda: gdf)

    conn = duckdb.connect()
    conn.execute("INSTALL spatial; LOAD spatial;")
    sess = DuckDBSession(conn)

    r1 = handle.as_duckdb_relation(sess)
    r2 = handle.as_duckdb_relation(sess)
    assert r1 == r2

    # Ensure the relation is queryable
    n = sess.execute(f"SELECT COUNT(*) FROM {r1}").fetchone()[0]
    assert int(n) == 2
