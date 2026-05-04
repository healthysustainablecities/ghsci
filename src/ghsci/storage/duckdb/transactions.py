"""Transaction primitives for DuckDB-backed adapters.

Per ``docs/architecture/02_DATABASE_ARCHITECTURE.md`` "Per-project
transaction primitive": every DuckDB write path that mutates more
than one statement (retire-then-insert, base-row-plus-closure,
indicator results spanning the result_set + per-feature rows) must
be atomic. A partial failure that leaves canonical state half-
mutated is unrecoverable in v1.

The single ``atomic()`` context manager below is the canonical
primitive — adapters consume it; nothing else in
``ghsci.storage.duckdb`` should open code BEGIN/COMMIT/ROLLBACK by
hand.
"""

from __future__ import annotations

import weakref
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb

# DuckDB connections don't permit attribute assignment, so we track
# "is this connection currently inside an atomic block?" via a
# module-level WeakSet so the entry disappears when the connection
# is garbage-collected.
_IN_ATOMIC: weakref.WeakSet[duckdb.DuckDBPyConnection] = weakref.WeakSet()


@contextmanager
def atomic(con: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """Run a block atomically on a DuckDB connection.

    **Reentrant**: nested ``atomic()`` calls on the same connection
    yield without opening a new transaction. The outermost block
    commits on success or rolls back on any exception; intermediate
    blocks are no-ops. This lets composer code (e.g. the loader DAG
    runner's ``apply_curated_write_batch``) wrap multiple repo
    methods — each of which independently uses ``atomic()`` to
    guarantee its own integrity — in one outer transaction without
    fighting the inner blocks.

    Defensively rolls back any dangling transaction first — DuckDB
    allows one transaction per connection; a leaked ``BEGIN`` from
    upstream would otherwise corrupt this block's atomicity contract.

    On success the outermost block is COMMITted. On any exception
    the outermost block is ROLLed back and the exception re-raised
    (inner blocks just propagate the exception; they do not roll
    back themselves).
    """

    if con in _IN_ATOMIC:
        # Already inside an outer atomic; this block becomes a no-op.
        # The outer block owns commit/rollback; an exception here
        # propagates and the outer block rolls back.
        yield
        return

    try:
        con.execute("ROLLBACK")
    except duckdb.Error:
        # No transaction was active — expected; ignore.
        pass
    con.execute("BEGIN")
    _IN_ATOMIC.add(con)
    try:
        yield
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        _IN_ATOMIC.discard(con)


__all__ = ["atomic"]
