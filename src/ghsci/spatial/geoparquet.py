"""The GeoParquet format every layer export and snapshot file is written in.

``ghsci.storage.duckdb.geoparquet.write_geoparquet`` is the one writer. These
are the numbers it writes with, kept here so the Postgres adapter and the
snapshot materializer can share them without importing DuckDB.

* **The native GEOMETRY type, beside a 1.x ``geo`` key.** GeoParquet 2.0 is
  Parquet's own GEOMETRY logical type, which carries the CRS on the column.
  DuckDB 1.5.6 can also write the ``geo`` key as version 2.0.0 (``'V2'``), but
  DuckDB 1.3.2 refuses such a file outright ("Geoparquet version 2.0.0 is not
  supported"), while it reads the same column under a 1.0.0 key. ``'BOTH'``
  writes that: one key, and the native type with its CRS. Moving to ``'V2'``
  is this constant alone, once 1.x readers stop mattering.
* **DuckDB writes the ``geo`` key itself**, from the statistics it gathers on
  the way: geometry types and bounding box included. Passing a second one
  through ``KV_METADATA`` gave every file two ``geo`` keys that disagreed
  (1.1.0 with no types against DuckDB's 1.0.0), and Parquet says nothing about
  which of two equal keys wins.
* **OGC:CRS84.** Every export is longitude/latitude in that order, which is
  what OGC:CRS84 means; EPSG:4326 declares latitude first. It is also the CRS a
  ``geo`` key without one stands for, so the key stays as it was.
* **zstd at level 3, 100,000-row groups**, for the snapshot's long tables and
  scope too. Level 3 is zstd's own default and what DuckDB already wrote.
  Level 15 was measured on ``bench/bench_snapshots.py`` at 200,000 cells: the
  DuckDB export took 18.3 s instead of 2.4 s for a snapshot 2% smaller, and
  the DuckDB edition spends that time holding the process-wide DuckDB lock,
  which every tile and API read waits on.
* **Hilbert order.** Rows go out ordered by ``ST_Hilbert`` over the layer's own
  extent, then by id, so each row group covers a compact patch of the city and
  its bounding-box statistics let a reader skip it. The readers in this
  codebase join or key by id, and none depends on the row order.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

#: DuckDB's ``GEOPARQUET_VERSION`` COPY option (see the module docstring).
GEOPARQUET_VERSION = "BOTH"

#: Name of the geometry column every export writes.
GEOMETRY_COLUMN = "geometry"

#: The CRS every export declares: longitude/latitude, in that order.
EXPORT_CRS = "OGC:CRS84"

PARQUET_COMPRESSION = "zstd"
PARQUET_COMPRESSION_LEVEL = 3

#: Rows per parquet row group. DuckDB fills a group in whole 2,048-row
#: vectors, so its full groups hold 100,352.
PARQUET_ROW_GROUP_SIZE = 100_000


_KEY = re.compile(r"[a-z][a-z0-9_]*")


def layer_file_metadata(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The key-value pairs a layer export writes beside ``geo`` (the snapshot's
    ``attribution``). A key is a lowercase name, since DuckDB's writer takes the
    pairs as a struct literal, and ``geo`` stays DuckDB's own (see above)."""
    pairs = dict(extra or {})
    for key in pairs:
        if key == "geo" or not _KEY.fullmatch(key):
            raise ValueError(f"invalid GeoParquet metadata key: {key!r}")
    return pairs


__all__ = [
    "EXPORT_CRS",
    "GEOMETRY_COLUMN",
    "GEOPARQUET_VERSION",
    "PARQUET_COMPRESSION",
    "PARQUET_COMPRESSION_LEVEL",
    "PARQUET_ROW_GROUP_SIZE",
    "layer_file_metadata",
]
