"""The one GeoParquet writer, and the GeoPackage one for downloads.

Every GeoParquet file GHSCI publishes, the layer files of a generation snapshot,
is one DuckDB ``COPY`` built here, whichever edition produced the rows. The
DuckDB edition hands ``write_geoparquet`` a query on its project connection; the
Postgres edition streams WKB out of PostGIS into ``write_arrow_geoparquet``,
which lands it in an in-memory DuckDB first. What the file holds, and why, is
in ``ghsci.spatial.geoparquet``.

The network artifact is not written here. It is the loader's, GeoArrow-encoded,
and its row order is part of its identity (sample points are numbered in it),
so a snapshot references it rather than copying it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ghsci.spatial.geoparquet import (
    EXPORT_CRS,
    GEOMETRY_COLUMN,
    GEOPARQUET_VERSION,
    PARQUET_COMPRESSION,
    PARQUET_COMPRESSION_LEVEL,
    PARQUET_ROW_GROUP_SIZE,
    layer_file_metadata,
)
from ghsci.storage.duckdb._shared import quote_literal
from ghsci.storage.ids import FeatureId

#: The COPY options of every parquet file written through DuckDB, the
#: snapshot's long tables included.
PARQUET_COPY_OPTIONS = (
    f"FORMAT parquet, COMPRESSION {PARQUET_COMPRESSION}, "
    f"COMPRESSION_LEVEL {PARQUET_COMPRESSION_LEVEL}, "
    f"ROW_GROUP_SIZE {PARQUET_ROW_GROUP_SIZE}"
)


def write_geoparquet(
    con: Any,
    *,
    select_sql: str,
    params: Sequence[Any] = (),
    output_path: Path,
    key: Sequence[str] = ("id",),
    file_metadata: Mapping[str, str] | None = None,
) -> None:
    """Write the rows of ``select_sql`` to ``output_path`` as GeoParquet.

    ``select_sql`` yields a ``geometry`` column of type GEOMETRY in
    longitude/latitude, and ``con`` has the spatial extension loaded
    (``ST_Hilbert``). ``params`` bind inside ``select_sql``, in its textual
    order. ``key`` breaks ties between rows at one Hilbert index, so the order
    is total and a re-export of unchanged data is byte-identical.
    ``file_metadata`` is written beside ``geo`` (``layer_file_metadata``).

    The rows are materialized once: the Hilbert curve spans the layer's own
    extent, so no row can be placed before every row has been read, and the
    export query (an indicator pivot, a join) must not run twice.
    """
    geometry = GEOMETRY_COLUMN
    tiebreak = "".join(f", layer.{column}" for column in key)
    # Keys are checked names; the values are bound.
    metadata = layer_file_metadata(file_metadata)
    kv = (
        ", KV_METADATA {" + ", ".join(f"{name}: ?" for name in metadata) + "}"
        if metadata
        else ""
    )
    sql = (
        f"COPY (WITH layer AS MATERIALIZED ({select_sql}), "  # noqa: S608 - the caller's query, constants
        f"extent AS (SELECT ST_Extent(ST_Extent_Agg({geometry})) AS box FROM layer) "
        f"SELECT * REPLACE (ST_SetCRS({geometry}, '{EXPORT_CRS}') AS {geometry}) "
        f"FROM layer ORDER BY ST_Hilbert(layer.{geometry}, "
        f"(SELECT box FROM extent)){tiebreak}"
        f") TO {quote_literal(str(output_path))} ({PARQUET_COPY_OPTIONS}, "
        f"GEOPARQUET_VERSION '{GEOPARQUET_VERSION}'{kv})"
    )
    con.execute(sql, [*params, *metadata.values()])


def write_geopackage(
    con: Any,
    *,
    select_sql: str,
    params: Sequence[Any] = (),
    output_path: Path,
    layer_name: str,
    description: str | None = None,
) -> None:
    """Write the rows of ``select_sql`` to ``output_path`` as one GeoPackage
    layer, for a download (a snapshot file is never one).

    ``select_sql`` yields a ``geometry`` column in longitude/latitude, on a
    ``spatial_session`` (``geometry_always_xy``, so GDAL keeps that order).
    ``description`` goes to the layer's ``gpkg_contents.description``."""
    options = (
        f", LAYER_CREATION_OPTIONS ({quote_literal('DESCRIPTION=' + description)})"
        if description
        else ""
    )
    con.execute(
        f"COPY ({select_sql}) TO {quote_literal(str(output_path))} "  # noqa: S608 - the caller's query, constants
        f"(FORMAT GDAL, DRIVER 'GPKG', SRS 'EPSG:4326', "
        f"LAYER_NAME {quote_literal(layer_name)}{options})",
        list(params),
    )


def write_arrow_geoparquet(
    rows: Any,
    *,
    output_path: Path,
    key: Sequence[str] = ("id",),
    file_metadata: Mapping[str, str] | None = None,
) -> None:
    """``write_geoparquet`` for rows that are not in DuckDB.

    ``rows`` is an Arrow table or ``RecordBatchReader`` whose ``geometry``
    column is WKB in longitude/latitude. A reader is consumed once, in bounded
    batches, but the in-memory DuckDB holds the whole layer before the first
    row is written, for the reason ``write_geoparquet`` gives.
    The temporary session applies memory/thread/spill quotas. Blocking
    materialization and sorting can spill, but Arrow/native allocations are
    not all covered by DuckDB's buffer limit; this is not an RSS guarantee.
    """
    from ghsci.storage.duckdb.spatial_session import spatial_session

    geometry = GEOMETRY_COLUMN
    with spatial_session() as con:
        con.register("arrow_rows", rows)
        write_geoparquet(
            con,
            select_sql=(
                f"SELECT * REPLACE (ST_GeomFromWKB({geometry}) AS {geometry}) "  # noqa: S608 - constant column name
                "FROM arrow_rows"
            ),
            output_path=output_path,
            key=key,
            file_metadata=file_metadata,
        )


def add_value_column(
    source: Path,
    *,
    column: str,
    values: Mapping[FeatureId, float | None],
    output_path: Path,
    file_metadata: Mapping[str, str] | None = None,
) -> None:
    """Write the layer file ``source`` again with a DOUBLE ``column``, before its
    geometry: each feature's number in ``values``, null where it has none. A grid's
    values are in a raster file, where no query of either edition can join them."""
    import pyarrow as pa

    from ghsci.storage.duckdb.spatial_session import spatial_session

    if not column.isidentifier():
        raise ValueError(f"invalid column name: {column!r}")
    with spatial_session() as con:
        con.register(
            "by_id",
            pa.table(
                {
                    "id": pa.array([str(fid) for fid in values], pa.string()),
                    "value": pa.array(values.values(), pa.float64()),
                }
            ),
        )
        write_geoparquet(
            con,
            select_sql=(
                f"SELECT l.* EXCLUDE ({GEOMETRY_COLUMN}), v.value AS {column}, "  # noqa: S608 - checked and constant names
                f"l.{GEOMETRY_COLUMN} FROM read_parquet(?) l LEFT JOIN by_id v USING (id)"
            ),
            params=[str(source)],
            output_path=output_path,
            file_metadata=file_metadata,
        )


__all__ = [
    "PARQUET_COPY_OPTIONS",
    "add_value_column",
    "write_arrow_geoparquet",
    "write_geopackage",
    "write_geoparquet",
]
