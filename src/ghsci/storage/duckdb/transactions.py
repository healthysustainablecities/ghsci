"""Transaction primitives for DuckDB-backed adapters.

Per ``docs/architecture/02_DATABASE_ARCHITECTURE.md`` "Cross-DB
references and transaction policy": every DuckDB write path that
mutates more than one statement (retire-then-insert, base-row-plus-
closure, indicator results spanning the result_set + per-feature
rows) must be atomic. A partial failure that leaves canonical state
half-mutated is unrecoverable in v1.

The single ``atomic()`` context manager below is the canonical
primitive — adapters consume it; nothing else in
``ghsci.storage.duckdb`` should open code BEGIN/COMMIT/ROLLBACK by
hand.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import duckdb


@contextmanager
def atomic(con: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """Run a block atomically on a DuckDB connection.

    Defensively rolls back any dangling transaction first — DuckDB
    allows one transaction per connection; a leaked ``BEGIN`` from
    upstream would otherwise corrupt this block's atomicity contract.

    On success the block is COMMITted. On any exception the block is
    ROLLed back and the exception re-raised.

    **Contract: must NOT nest.** Calling ``atomic()`` inside another
    ``atomic()`` on the same connection causes the inner enter to
    ROLLBACK the outer transaction. Adapters must compose by chaining
    method calls, not by nesting context managers. The single-writer-
    per-project rule means there is no caller that legitimately needs
    nesting; if a future use case demands it, that's the trigger to
    introduce DuckDB savepoints (deliberately deferred until v1.x
    matures their support).
    """

    try:
        con.execute("ROLLBACK")
    except duckdb.Error:
        # No transaction was active — expected; ignore.
        pass
    con.execute("BEGIN")
    try:
        yield
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


__all__ = ["atomic"]
