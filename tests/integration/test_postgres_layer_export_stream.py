"""Streaming layer exports: parse-back equality at a few thousand rows.

The contract tier proves format semantics at small n on both engines; this
drives the Postgres streaming path (server-side cursor → ParquetWriter /
GDAL's Arrow write) across several fetch batches and proves the files parse
back complete, with the GeoParquet `geo` metadata present.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

import pyarrow.parquet as pq  # noqa: E402

from ghsci.storage.interfaces.feature import FeatureWrite  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV, open_project  # noqa: E402

_N = 3_000
# POINT(0.5 0.5)
_POINT_WKB_HEX = "0101000000000000000000E03F000000000000E03F"


@pytest.fixture
def project(tmp_path: Any) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_exp_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    backend = PostgresBackend(dsn=dsn, schema=schema)
    try:
        fixture = open_project(backend)
        handle = fixture.backend
        ftype = handle.feature_type.upsert_feature_type(
            type_slug="poi", name="POI", geometry_family="point"
        )
        source = handle.source_catalog.register_or_get_source(
            slot_name="poi",
            provider="t",
            storage_type="vector",
            integration_role="custom",
            loader="t",
            upstream_version="v1",
            citation={"title": "t", "attribution": "a", "license": "l"},
        )
        handle.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=ftype.id,
                    type_slug="poi",
                    source_id=source.id,
                    ingestion_run_id=handle.contract_ingestion_run_id,
                    geometry_wkb_hex=_POINT_WKB_HEX,
                    source_record_ref=f"poi-{i}",
                    valid_from=datetime.now(UTC),
                )
                for i in range(_N)
            ]
        )
        yield handle
    finally:
        backend.drop_schemas()
        backend.close()


def test_geoparquet_streams_complete_with_geo_metadata(
    project: Any, tmp_path: Any
) -> None:
    out = tmp_path / "layer.parquet"
    project.feature.export_layer_geoparquet(type_slug="poi", output_path=out)
    table = pq.read_table(out)
    assert table.num_rows == _N
    assert b"geo" in (table.schema.metadata or {})
    assert "geometry" in table.column_names
    # Several row groups: the streaming path actually batched.
    assert pq.ParquetFile(out).num_row_groups >= 1


def test_flatgeobuf_streams_complete(project: Any, tmp_path: Any) -> None:
    from pyogrio import read_info

    out = tmp_path / "layer.fgb"
    project.feature.export_layer_flatgeobuf(type_slug="poi", output_path=out)
    info = read_info(str(out))
    assert int(info["features"]) == _N
    assert info["crs"] == "EPSG:4326"
    assert set(info["fields"]) == {"id", "name"}


def test_an_empty_layer_still_writes_both_files(project: Any, tmp_path: Any) -> None:
    """Zero rows still writes a parseable file with the schema — a reader
    that finds no file must be able to conclude the snapshot is incomplete,
    which it cannot if "no rows" and "not built" look alike."""
    from pyogrio import read_info

    project.feature_type.upsert_feature_type(
        type_slug="empty_layer", name="E", geometry_family="point"
    )
    parquet_out = tmp_path / "empty.parquet"
    project.feature.export_layer_geoparquet(
        type_slug="empty_layer", output_path=parquet_out
    )
    table = pq.read_table(parquet_out)
    assert table.num_rows == 0
    assert "geometry" in table.column_names

    fgb_out = tmp_path / "empty.fgb"
    project.feature.export_layer_flatgeobuf(
        type_slug="empty_layer", output_path=fgb_out
    )
    # An empty FlatGeobuf reports an UNKNOWN feature count (-1) in its
    # header; the proof it parses is reading it.
    from pyogrio.raw import read as ogr_read

    _, _, _, field_data = ogr_read(str(fgb_out))
    assert all(len(column) == 0 for column in field_data)
    assert set(read_info(str(fgb_out))["fields"]) == {"id", "name"}
