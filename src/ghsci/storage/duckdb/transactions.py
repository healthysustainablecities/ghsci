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

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import duckdb

from ghsci.performance import current_task_performance

# ONE process-wide reentrant lock serializing ALL DuckDB work in the process.
#
# Why process-wide and not per-connection (the prior shape): the DuckDB
# **spatial extension** (and its bundled GEOS / GDAL / PROJ) keeps
# **process-global** native state. Two *different* DuckDB connections running
# spatial SQL at the same time — e.g. an apply loader's ``spatial_session``
# in-memory connection scanning a GeoParquet, and an API thread serving an
# Explore ``/geojson`` read on the per-project connection — race in that
# shared native state and trip ``malloc`` heap-corruption / SIGABRT, even
# though each connection's own cursor state is isolated. A per-connection lock
# can't serialize across connections, so it must be a single global lock.
#
# RLock is reentrant on the same thread, so nested ``atomic()`` /
# ``serialization_lock()`` acquisitions (composer methods, ``ThreadSafeConnection``
# execute inside an ``atomic()`` block) don't deadlock. Cost: at most one DuckDB
# query runs at a time process-wide — correct and ample for the single-tenant,
# single-machine v1 (one apply at a time + light Explore traffic).
_GLOBAL_LOCK = threading.RLock()

# Per-thread, per-connection depth counter (keyed on ``id(con)``) so ``atomic()``
# issues BEGIN/COMMIT exactly once on the OUTERMOST block *for that connection*
# (transactions are still per-connection even though the lock is global).
_local = threading.local()


def _is_no_active_transaction(exc: BaseException) -> bool:
    """Whether a failed ROLLBACK simply had nothing to roll back.

    DuckDB says ``cannot rollback - no transaction is active`` when the
    transaction was already resolved — by a nested ``atomic()`` block, or by
    DuckDB auto-aborting. That is a KNOWN state, not an uncertain one, so it
    must not be treated as grounds for poisoning the connection.
    """
    return isinstance(exc, duckdb.Error) and "no transaction is active" in str(exc)


def serialization_lock(con: object = None) -> threading.RLock:
    """The process-wide DuckDB serialization lock.

    The same reentrant lock ``atomic()`` uses. ``ThreadSafeConnection`` and
    ``spatial_session`` acquire it around *every* statement (reads included),
    so the whole surface — plain reads, ``atomic()`` writes, cursor work,
    in-memory parquet scans — serializes on one lock: only one DuckDB query
    runs at a time across all threads and all connections. ``con`` is accepted
    for call-site readability but ignored (the lock is global). See the module
    docstring for why per-connection locking is insufficient.
    """
    return _GLOBAL_LOCK


@contextmanager
def atomic(con: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """Run a block atomically on a DuckDB connection.

    **Thread-serialized**: the process-wide ``_GLOBAL_LOCK`` serializes
    outer ``atomic()`` blocks across threads (and against all other DuckDB
    work — reads, spatial sessions). Reentrant on the same thread for
    composer-style usage (a method that wraps repo methods which each use
    ``atomic()``).

    Defensively rolls back any dangling transaction first — DuckDB
    allows one transaction per connection; a leaked ``BEGIN`` from
    upstream would otherwise corrupt this block's atomicity contract.

    On success the outermost block is COMMITted. On any exception
    the outermost block is ROLLed back and the exception re-raised
    (inner blocks just propagate; they do not roll back themselves).
    """

    lock = _GLOBAL_LOCK
    if not hasattr(_local, "depth"):
        _local.depth = {}
    cid = id(con)

    recorder = current_task_performance()
    wait_started = time.perf_counter() if recorder is not None else 0.0
    lock.acquire()
    if recorder is not None:
        recorder.record_db_wait(time.perf_counter() - wait_started)
    try:
        depth = _local.depth.get(cid, 0)
        is_outer = depth == 0
        _local.depth[cid] = depth + 1
        try:
            if is_outer:
                try:
                    con.execute("ROLLBACK")
                except duckdb.Error:
                    # No transaction was active — expected; ignore.
                    #
                    # Deliberately NARROW (duckdb.Error, not Exception), unlike
                    # the failure-path rollback below. This one ENTERS a new
                    # block: on a poisoned connection it raises
                    # DatabaseInvalidatedError, which is not a duckdb.Error and
                    # so escapes here — the intended fail-fast, refusing to open
                    # a transaction on a dead instance. Widening this catch to
                    # Exception would silently swallow that and let the block
                    # proceed.
                    pass
                con.execute("BEGIN")
            try:
                yield
                if is_outer:
                    con.execute("COMMIT")
            except Exception as exc:
                rollback_failed = False
                if is_outer:
                    try:
                        con.execute("ROLLBACK")
                    except Exception as rollback_exc:  # noqa: BLE001
                        # The rollback's own failure is EVIDENCE, never the error
                        # the caller sees. Catching Exception (not duckdb.Error)
                        # matters: on a poisoned connection this raises
                        # DatabaseInvalidatedError, which is not a duckdb.Error,
                        # and a narrower catch would let it REPLACE the original
                        # failure being reported.
                        #
                        # But "the rollback raised" is NOT the same as "the
                        # transaction state is unknown". A nested atomic() block
                        # (or DuckDB's own auto-abort) may already have resolved
                        # the transaction, so the outer rollback reports
                        # "cannot rollback - no transaction is active". That
                        # state is perfectly well known — there simply isn't one
                        # — and treating it as uncertain would poison a healthy
                        # connection on every nested failure.
                        rollback_failed = not _is_no_active_transaction(rollback_exc)
                        exc.add_note(
                            "rollback also failed: "
                            f"{type(rollback_exc).__name__}: {rollback_exc}"
                        )
                # Poison ONLY on uncertain transaction state — the one condition
                # this block uniquely knows about.
                #
                # It deliberately does NOT classify ``exc`` itself. The
                # classifier walks ``__context__``, and inside an ``except``
                # handler Python sets ``__context__`` to the exception being
                # handled — so an ``atomic()`` block opened while handling a
                # PROJECT-database fatal would see that fatal in its chain and
                # poison the GLOBAL connection, which is perfectly healthy.
                # Recording why one database died would then kill the database
                # holding the record.
                #
                # Nothing is lost: a genuine fatal is already poisoned by
                # ``ThreadSafeConnection._invoke_native``, on exactly the
                # connection whose statement produced it. This clause only adds
                # the case DuckDB cannot report — a ROLLBACK that failed, leaving
                # a transaction state we can no longer name.
                if rollback_failed:
                    poison = getattr(con, "poison", None)
                    if callable(poison):
                        # No-ops on a raw connection: MigrationRunner runs before
                        # any ThreadSafeConnection exists, and there the open
                        # itself fails, which is the correct outcome.
                        poison(f"rollback failed; transaction state unknown: {exc}")
                raise  # always the ORIGINAL
        finally:
            if depth == 0:
                _local.depth.pop(cid, None)
            else:
                _local.depth[cid] = depth
    finally:
        lock.release()


__all__ = ["atomic", "serialization_lock"]
