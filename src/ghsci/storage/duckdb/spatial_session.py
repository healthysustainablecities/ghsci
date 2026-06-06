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

    **Thread safety**: the yielded connection is a ``ThreadSafeConnection``,
    so every ``execute`` acquires the process-wide DuckDB serialization lock.
    This is essential — the spatial extension's GEOS/GDAL/PROJ state is
    process-global, so a spatial scan on *this* in-memory connection running
    concurrently with a spatial query on the project connection (e.g. an
    Explore ``/geojson`` read during an apply) would otherwise corrupt the
    shared native heap. See the ``transactions.py`` module docstring.
    Closes the underlying connection on exit even on exception."""
    # Imported here to avoid import-order coupling with the wrapper module.
    from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection

    raw = duckdb.connect(":memory:")
    raw.execute("INSTALL spatial; LOAD spatial;")
    con = ThreadSafeConnection(raw)
    try:
        yield con
    finally:
        con.close()


__all__ = ["spatial_session"]
