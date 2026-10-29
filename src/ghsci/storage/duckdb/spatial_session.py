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

:func:`spatial_extension_versions` reads, the same way, the versions a result
records of the extension (``_code_identity.software_versions``).
"""

from __future__ import annotations

import functools
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Any

import duckdb

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb._session import configure_scan_session
from ghsci.storage.duckdb.transactions import serialization_lock


@contextmanager
def spatial_session(
    *,
    deployment: DeploymentConfig | None = None,
    scratch_dir: Path | None = None,
) -> Iterator[Any]:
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
    Closes the underlying connection on exit even on exception.

    Engine memory is capped at 4 GiB or a quarter of the worker RSS budget,
    whichever is smaller; DuckDB's limit is not an RSS limit. Scratch has a
    per-session quota and is removed after close. Pass ``scratch_dir`` to keep
    it under a worker's monitored root. Normal opens LOAD cached spatial; a
    missing binary retains standalone first-use installation. Production must
    preinstall in its service account before accepting work.
    """
    # Imported here to avoid import-order coupling with the wrapper module.
    from ghsci.storage.duckdb.connection import _load_spatial
    from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection

    settings = deployment or DeploymentConfig()
    budget = settings.executor.worker_memory_limit_bytes
    memory_mib = min(4096, max(1, budget // (4 * 1024**2))) if budget else 4096
    # Each session owns its spill directory, and removes it after the native
    # connection has closed. Callers may place it in the worker's scratch root.
    with TemporaryDirectory(prefix="ghsci-spatial-", dir=scratch_dir) as spill:
        with serialization_lock():
            raw = duckdb.connect(":memory:")
            con = ThreadSafeConnection(raw)
            try:
                _load_spatial(con)
                configure_scan_session(
                    con,
                    memory_limit_mib=memory_mib,
                    threads=settings.executor.cpu_workers,
                    spill_dir=spill,
                    scratch_limit_bytes=settings.executor.worker_scratch_limit_bytes,
                )
                con.execute(
                    "SET geometry_minimum_shredding_size = ?",
                    [
                        settings.storage.geometry_shredding_min_rows,
                    ],
                )
            except BaseException:
                con.close()
                raise
        try:
            yield con
        finally:
            con.close()


#: What a result records of the spatial extension. DuckDB 1.5's extension reports
#: its own build and the PROJ it runs (``DuckDB_Proj_Version``); it has no function
#: that names the GDAL or GEOS it was built with, or the EPSG registry inside its
#: PROJ database, so those three are always unknown rather than guessed from the
#: extension's build manifest.
_SPATIAL_VERSION_KEYS = (
    "duckdb_spatial",
    "duckdb_spatial_proj",
    "duckdb_spatial_gdal",
    "duckdb_spatial_geos",
    "duckdb_spatial_epsg",
)


@functools.cache
def spatial_extension_versions() -> Mapping[str, str]:
    """The spatial extension's version and its PROJ's, as this process loads
    them, under :data:`_SPATIAL_VERSION_KEYS`; ``"unknown"`` for each it cannot
    read, including all of them when the extension cannot be loaded."""
    versions = dict.fromkeys(_SPATIAL_VERSION_KEYS, "unknown")
    try:
        con = _load_spatial_probe()
    except Exception:  # noqa: BLE001 - a record of versions, never a gate
        return MappingProxyType(versions)
    try:
        build = con.execute(
            "SELECT extension_version FROM duckdb_extensions() "
            "WHERE extension_name = 'spatial' AND loaded"
        ).fetchone()
        if build is not None and build[0]:
            versions["duckdb_spatial"] = str(build[0])
        versions["duckdb_spatial_proj"] = str(
            con.execute("SELECT DuckDB_Proj_Version()").fetchone()[0]
        )
    except Exception:  # noqa: BLE001 - an extension without the function keeps "unknown"
        pass
    finally:
        con.close()
    return MappingProxyType(versions)


def _load_spatial_probe() -> Any:
    """An in-memory connection with spatial LOADed, never INSTALLed: reading a
    version must not download an extension (``preinstall_spatial`` does that)."""
    from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection

    with serialization_lock():
        con = ThreadSafeConnection(duckdb.connect(":memory:"))
        try:
            con.execute("LOAD spatial")
        except BaseException:
            con.close()
            raise
    return con


__all__ = ["spatial_extension_versions", "spatial_session"]
