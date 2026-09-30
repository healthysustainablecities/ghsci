"""In-memory analytical scratch for indicator kernels.

Some kernels produce a large intermediate relation that is cheapest to reduce
relationally — the neighbourhood-density memo did, joining ~27.6 M
``(source, node)`` reachability pairs to a node→cell map and aggregating per
source: 6.7 s and ~2.6 GB as Python sets and dicts at Turin scale, 0.8 s and a
bounded working set as one hash aggregate over Arrow. It now reduces inside its
search instead, so no built-in kernel binds anything here.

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

_MEMORY_LIMIT = "2GB"
"""Ceiling for one indicator's scratch database.

Generous against the workload it was sized for — the density reduction bound
~220 MB of Arrow at Turin scale — and deliberately well under the worker's own RSS
budget, so exceeding it raises a catchable DuckDB error rather than tripping the
external SIGTERM that would take the whole run down.
"""


class DuckdbAnalyticalScratch:
    """One indicator's disposable in-memory DuckDB.

    The connection is opened on first use, so an indicator that never asks for
    scratch pays nothing.
    """

    def __init__(
        self, *, threads: int | None = None, memory_limit: str = _MEMORY_LIMIT
    ) -> None:
        self._con: duckdb.DuckDBPyConnection | None = None
        self._threads = threads
        self._memory_limit = memory_limit
        self._registered: list[str] = []

    def _connection(self) -> duckdb.DuckDBPyConnection:
        if self._con is None:
            con = duckdb.connect(":memory:")
            # This connection does NOT go through `connection.configure_pragmas`,
            # which is the funnel for every *canonical* connection — it would
            # apply spatial and project-shaped settings this scratch has no use
            # for. But the resource ceiling is not optional: without an explicit
            # limit DuckDB helps itself to ~80% of host RAM and every core, and
            # the worker's own RSS ceiling is enforced externally by SIGTERM
            # (`worker_runner`), so an overshoot KILLS the run instead of raising
            # something a kernel can catch and fall back from.
            con.execute(f"PRAGMA memory_limit = '{self._memory_limit}'")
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
