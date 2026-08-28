"""Streaming parquet writes for the Postgres adapter's long-table exports.

A snapshot's observation file is one row per current observation — millions at
metro scale — so these exports never call ``fetchall``. A server-side cursor
feeds ``ParquetWriter`` one row group at a time, which keeps peak memory at the
batch rather than the table. (The layer exports do materialise, matching what
the FlatGeobuf export already does: a layer is bounded by its feature count,
and its geometry has to be handed to the writer as one array anyway.)
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq

from ghsci.spatial.geoparquet import PARQUET_ROW_GROUP_SIZE

#: Rows pulled from the server per round trip. Matches the parquet row-group
#: size so one fetch fills exactly one row group.
FETCH_BATCH = PARQUET_ROW_GROUP_SIZE


def stream_query_to_parquet(
    conn: psycopg.Connection[Any],
    *,
    sql: str,
    params: Sequence[Any],
    schema: pa.Schema,
    output_path: Path,
    cursor_name: str,
) -> None:
    """Run ``sql`` on a server-side cursor and write it out as parquet.

    An empty result still writes a file — with the schema and zero rows. A
    reader that finds no file must be able to conclude the snapshot is
    incomplete, which it cannot do if "no rows" and "not built" look alike.
    """
    with conn.cursor(name=cursor_name) as cur:
        cur.itersize = FETCH_BATCH
        cur.execute(sql, params)
        with pq.ParquetWriter(output_path, schema, compression="zstd") as writer:
            while batch := cur.fetchmany(FETCH_BATCH):
                writer.write_table(
                    pa.Table.from_arrays(
                        [
                            pa.array([row[index] for row in batch], type=field.type)
                            for index, field in enumerate(schema)
                        ],
                        schema=schema,
                    )
                )


__all__ = ["FETCH_BATCH", "stream_query_to_parquet"]
