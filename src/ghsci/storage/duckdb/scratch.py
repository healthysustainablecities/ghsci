"""In-memory analytical scratch for indicator kernels.

Some kernels produce a large intermediate relation that is cheapest to reduce
relationally — the neighbourhood-density memo joins ~27.6 M ``(source, node)``
reachability pairs to a node→cell map and aggregates per source. Expressed as
Python sets and dicts that is 6.7 s and ~2.6 GB at Turin scale; as one hash
aggregate over Arrow it is 0.8 s and a bounded working set.

This is a **scratch** surface, deliberately not a repository port:

- it is an in-memory database, created lazily and dropped when the indicator
  finishes, so nothing here can outlive or corrupt canonical state;
- it never attaches the project database and never sees ``curated.*``;
- the spatial extension is never loaded — this is integer and float relational
  work, and loading spatial is what forces the process-wide serialization.

Kernels reach it through ``IndicatorContext.scratch`` (typed as the
``AnalyticalScratch`` protocol in ``indicators/idl.py``, so no kernel imports
``duckdb``). Durable results still go back through the worker; a kernel that
tried to persist from here would be writing to a database that is about to be
discarded.
"""

from __future__ import annotations

from typing import Any

import duckdb

from ghsci.storage.duckdb.transactions import serialization_lock


class DuckdbAnalyticalScratch:
    """One indicator's disposable in-memory DuckDB.

    The connection is opened on first use, so an indicator that never asks for
    scratch pays nothing.
    """

    def __init__(self, *, threads: int | None = None) -> None:
        self._con: duckdb.DuckDBPyConnection | None = None
        self._threads = threads
        self._registered: list[str] = []

    def _connection(self) -> duckdb.DuckDBPyConnection:
        if self._con is None:
            con = duckdb.connect(":memory:")
            if self._threads is not None:
                con.execute(f"PRAGMA threads={int(self._threads)}")
            self._con = con
        return self._con

    def register(self, name: str, relation: Any) -> None:
        """Bind an Arrow table (or any DuckDB-registerable object) to ``name``.

        Arrow binding is zero-copy, which is the point: the caller's columnar
        buffers are read in place rather than converted row by row.
        """
        with serialization_lock():
            self._connection().register(name, relation)
        if name not in self._registered:
            self._registered.append(name)

    def arrow(self, sql: str, params: list[Any] | None = None) -> Any:
        """Run ``sql`` and return the result as an Arrow **table**.

        ``.arrow()`` yields a ``RecordBatchReader`` on DuckDB 1.5.x and a
        ``Table`` on older builds, so the reader is drained here — callers index
        columns and must not receive a one-shot stream.
        """
        with serialization_lock():
            connection = self._connection()
            cur = connection.execute(sql, params) if params else connection.execute(sql)
            result = cur.arrow()
        reader = getattr(result, "read_all", None)
        return reader() if callable(reader) else result

    def execute(self, sql: str, params: list[Any] | None = None) -> None:
        """Run ``sql`` for effect (``CREATE TEMP TABLE``, ``INSERT``, …)."""
        with serialization_lock():
            if params:
                self._connection().execute(sql, params)
            else:
                self._connection().execute(sql)

    def close(self) -> None:
        if self._con is None:
            return
        with serialization_lock():
            for name in self._registered:
                try:
                    self._con.unregister(name)
                except duckdb.Error:  # pragma: no cover - best effort teardown
                    pass
            self._con.close()
        self._registered.clear()
        self._con = None


__all__ = ["DuckdbAnalyticalScratch"]
