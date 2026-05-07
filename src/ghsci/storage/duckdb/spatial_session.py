"""Lightweight DuckDB-spatial in-memory session for query-only
parquet reads.

Per ``docs/architecture/03_STORAGE_ABSTRACTION.md`` the rule "domain
code does not ``import duckdb``" is about *canonical persistence*:
loaders / indicators / API code must not bind their write paths to
DuckDB SQL because the v1.x forward path is PostgreSQL/PostGIS via
the repository ports.

Read-side parquet scanning is a different concern — DuckDB-spatial
is the architecture's chosen query engine for the Standardized zone
(per ``05_DATA_PIPELINE.md`` "Loader contract"). Loaders that need
to scan a Standardized GeoParquet (PoiLoader, NetworkLoader,
OpenSpaceLoader, …) call into this helper instead of importing
``duckdb`` directly. The single audit point keeps the spatial
extension bootstrap consistent and lets us swap engines later
(e.g. PostGIS via ``ogr2ogr`` ingest) without touching every loader.

Usage:

    from ghsci.storage.duckdb.spatial_session import spatial_session

    with spatial_session() as con:
        rows = con.execute("SELECT ... FROM read_parquet(?)", [path]).fetchall()
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import duckdb


@contextmanager
def spatial_session() -> Iterator[Any]:
    """In-memory DuckDB connection with the spatial extension loaded.

    Cheap to open (millisecond-class for a fresh in-memory DB +
    extension load). Read-only by convention — loaders that need to
    *write* canonical rows must do so via the project backend's
    repository ports, not by mutating tables in this session.
    Yields the raw ``duckdb.DuckDBPyConnection``; closes it on exit
    even on exception."""
    con = duckdb.connect(":memory:")
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        yield con
    finally:
        con.close()


__all__ = ["spatial_session"]
