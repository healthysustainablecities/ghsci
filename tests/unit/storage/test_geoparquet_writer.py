"""The one GeoParquet writer, fed directly.

The layer exports reach ``write_geoparquet`` from a database: the DuckDB
edition with a query on its project connection, the Postgres edition with the
rows it streams out of PostGIS. This drives the second door, an Arrow stream of
WKB, with no database behind it, and reads each file back the way an outside
reader would (``tests/_support/geoparquet.py``).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import shapely
from shapely.geometry import box

from ghsci.spatial.geoparquet import PARQUET_ROW_GROUP_SIZE
from ghsci.storage.duckdb.geoparquet import write_arrow_geoparquet
from tests._support.geoparquet import (
    assert_geoparquet,
    assert_hilbert_order,
    geo_keys,
    grid_cell_order,
    row_group_sizes,
)

pytestmark = pytest.mark.unit

_SCHEMA = pa.schema(
    [
        pa.field("id", pa.string()),
        pa.field("value", pa.float64()),
        pa.field("geometry", pa.binary()),
    ]
)


def _stream(rows: list[tuple[str, float, bytes]], batch: int) -> pa.RecordBatchReader:
    """``rows`` as the Postgres edition hands them over: bounded batches."""

    def batches() -> Iterator[pa.RecordBatch]:
        for start in range(0, len(rows), batch):
            chunk = rows[start : start + batch]
            yield pa.record_batch(
                [
                    pa.array([row[k] for row in chunk], type=f.type)
                    for k, f in enumerate(_SCHEMA)
                ],
                schema=_SCHEMA,
            )

    return pa.RecordBatchReader.from_batches(_SCHEMA, batches())


def test_a_stream_becomes_geoparquet_2_in_hilbert_order(tmp_path: Path) -> None:
    """Ids run row by row over a 4 x 4 grid; the file walks the Hilbert curve
    instead, and every column keeps its place and its values."""
    cells = [(i, j) for j in range(4) for i in range(4)]
    rows = [
        (f"cell-{n:02d}", float(n), shapely.to_wkb(box(i, j, i + 1, j + 1)))
        for n, (i, j) in enumerate(cells)
    ]
    output = tmp_path / "grid.parquet"

    write_arrow_geoparquet(_stream(rows, batch=5), output_path=output)

    assert_geoparquet(output, rows=len(rows))
    assert_hilbert_order(grid_cell_order(output, side=4))
    table = pq.read_table(output)
    assert table.column_names == ["id", "value", "geometry"]
    by_id = {row[0]: row for row in rows}
    for written in table.to_pylist():
        expected = by_id[written["id"]]
        assert written["value"] == expected[1]
        assert written["geometry"] == expected[2]


def test_rows_at_one_place_keep_their_key_order(tmp_path: Path) -> None:
    """The Hilbert index ties for rows with one geometry; the key breaks the
    tie, so the file is still deterministic."""
    point = shapely.to_wkb(shapely.Point(1.0, 2.0))
    output = tmp_path / "tied.parquet"

    write_arrow_geoparquet(
        _stream([("c", 3.0, point), ("a", 1.0, point), ("b", 2.0, point)], batch=2),
        output_path=output,
    )

    assert pq.read_table(output, columns=["id"]).column("id").to_pylist() == [
        "a",
        "b",
        "c",
    ]


def test_row_groups_hold_a_hundred_thousand_rows(tmp_path: Path) -> None:
    """DuckDB fills a row group in whole 2,048-row vectors, so each full group
    holds the target rounded up to the next vector."""
    rows = [
        (f"p{n:06d}", float(n), shapely.to_wkb(shapely.Point(n % 500, n // 500)))
        for n in range(250_000)
    ]
    output = tmp_path / "points.parquet"

    write_arrow_geoparquet(
        _stream(rows, batch=PARQUET_ROW_GROUP_SIZE), output_path=output
    )

    sizes = row_group_sizes(output)
    assert sum(sizes) == len(rows)
    assert len(sizes) == 3
    for size in sizes[:-1]:
        assert PARQUET_ROW_GROUP_SIZE <= size < PARQUET_ROW_GROUP_SIZE + 2048


def test_an_empty_stream_still_writes_the_file(tmp_path: Path) -> None:
    """ "No rows" and "not built" must not look alike to a snapshot reader.
    With nothing to describe DuckDB writes no `geo` key, but the column still
    carries the native GEOMETRY type, which is what DuckDB and GDAL read."""
    from tests._support.geoparquet import gdal_info, native_geometry_crs

    output = tmp_path / "empty.parquet"

    write_arrow_geoparquet(_stream([], batch=1), output_path=output)

    table = pq.read_table(output)
    assert table.num_rows == 0
    assert table.column_names == ["id", "value", "geometry"]
    assert geo_keys(output) == 0
    assert native_geometry_crs(output).to_string() == "OGC:CRS84"
    assert gdal_info(output)["features"] == 0
