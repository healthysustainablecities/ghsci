"""DuckDB connection lifecycle.

Per ``docs/architecture/02_DATABASE_ARCHITECTURE.md`` "DuckDB
requirements (v1)": every freshly-opened DuckDB connection must:

* ``INSTALL spatial; LOAD spatial;`` — the spatial extension is
  mandatory for ``GEOMETRY`` columns and R-tree indexes.
* Apply ``PRAGMA threads`` and ``PRAGMA memory_limit`` from
  ``DeploymentConfig.executor`` so DuckDB's internal parallelism
  and per-query memory use match the deployment's executor budget.

The functions here are the *only* place that touches
``duckdb.connect``; backends + adapters consume the resulting
connection.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import duckdb

from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.errors import DatabaseInvalidatedError, DbLockedError

__all__ = [
    "classify_duckdb_error",
    "database_has_lock_conflict",
    "fatal_subtype",
    "open_connection",
    "open_in_memory",
]

# Substrings DuckDB uses once an instance is fatally invalidated. Matched
# case-insensitively across the WHOLE exception chain — deliberately the same
# shape as the "lock" probe below, not a framework.
#
# Kept NARROW on purpose. Invalidation is something DuckDB asserts, never
# something we infer from a symptom: an "unsupported geometry type" can be an
# ordinary bad-input error, and not every checkpoint failure invalidates the
# instance. Treating either as fatal would poison connections that are fine.
_INVALIDATED_MARKERS = (
    "database has been invalidated",
    "must be restarted",
)

# Diagnostic only — narrows an ALREADY-established fatal to a known signature
# for the incident record. Never a trigger for invalidation.
_SUBTYPE_MARKERS = {
    "geometry_shredding_checkpoint": "unsupported geometry type in legacy geometry",
    "free_block_checkpoint": "free block",
    "checkpoint": "failed to create checkpoint",
}


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """``exc`` plus every ``__cause__`` / ``__context__`` behind it, cycle-safe.

    Walking the chain rather than just ``exc`` is the point: a fatal raised deep
    in a bulk insert routinely reaches the orchestrator wrapped in a loader's own
    exception, and both ``raise ... from`` and implicit ``__context__`` chaining
    occur across the write path.
    """
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        stack.extend(
            e for e in (current.__cause__, current.__context__) if e is not None
        )


def classify_duckdb_error(
    exc: BaseException,
    *,
    transaction_state_uncertain: bool = False,
    follow_chain: bool = True,
) -> Literal["invalidated", "locked", "ordinary"]:
    """Triage a failure from any DuckDB statement.

    ``"invalidated"`` — the instance is dead and the connection must be poisoned.
    ``"locked"`` — the transient single-writer conflict; safe to retry on a fresh
    connection. ``"ordinary"`` — constraint violation, bad SQL, a Python bug: the
    transaction rolls back and the connection stays usable.

    ``transaction_state_uncertain`` is passed by the caller (only ``atomic()``
    knows a ROLLBACK failed) rather than sniffed from a message: a connection
    whose transaction state we cannot name is not safe to reuse.

    Two passes, because **invalidated outranks locked** — a fatal whose
    ``__context__`` happens to mention a lock must never be downgraded to a
    retryable 409.

    ``follow_chain=False`` inspects ONLY ``exc``, and the statement guard uses
    it deliberately. Python sets ``__context__`` to whatever exception is
    currently being handled, so inside an ``except DatabaseInvalidatedError``
    block a perfectly benign error from an UNRELATED connection carries that
    fatal in its chain. Walking it there would let one database's death poison
    another — including the global database, while recording why the first one
    died. At the guard the exception comes straight from the DuckDB call and has
    not been wrapped yet, so its own type and message are the whole story; the
    chain only becomes meaningful further out, where a fatal genuinely arrives
    wrapped in a loader's exception.
    """
    if transaction_state_uncertain:
        return "invalidated"
    chain = list(_chain(exc)) if follow_chain else [exc]
    for current in chain:
        if isinstance(current, duckdb.FatalException | DatabaseInvalidatedError):
            return "invalidated"
        if any(marker in str(current).lower() for marker in _INVALIDATED_MARKERS):
            return "invalidated"
    for current in chain:
        if isinstance(current, DbLockedError):
            return "locked"
        if isinstance(current, duckdb.IOException) and "lock" in str(current).lower():
            return "locked"
    return "ordinary"


def fatal_subtype(exc: BaseException) -> str | None:
    """Known signature of an already-classified fatal, for the incident record.

    Diagnostic only: this narrows *why* a fatal happened, and must never be used
    to decide *whether* one did.
    """
    for current in _chain(exc):
        text = str(current).lower()
        for subtype, marker in _SUBTYPE_MARKERS.items():
            if marker in text:
                return subtype
    return None


def database_has_lock_conflict(path: Path) -> bool:
    """Return whether another process holds a conflicting DuckDB lock.

    This deliberately performs only a raw open/close probe: maintenance tooling uses it
    before deleting storage and must not create directories, install extensions, apply
    migrations, or otherwise mutate the database it is checking. Non-lock I/O errors
    are not reported as lock conflicts; the subsequent validated reset operation will
    surface any filesystem failure explicitly.
    """
    if not path.exists():
        return False
    try:
        duckdb.connect(str(path)).close()
    except duckdb.IOException as exc:
        return "lock" in str(exc).lower()
    return False


def _apply_pragmas(
    con: duckdb.DuckDBPyConnection, *, deployment: DeploymentConfig
) -> None:
    """Apply pragma defaults from ``DeploymentConfig.executor``."""

    threads = max(1, deployment.executor.cpu_workers)
    con.execute(f"PRAGMA threads = {threads}")
    # 4 GB default per the architecture doc; could be made configurable
    # if/when DeploymentConfig grows a `memory_limit_mb` knob.
    con.execute("PRAGMA memory_limit = '4GB'")
    # GEOMETRY shredding OFF (-1). Applied unconditionally: this function is the
    # single funnel for every connection GHSCI opens (global, cached project, and
    # the apply worker's standalone open), and it is a no-op on the global DB,
    # which declares no GEOMETRY columns. Scope is GLOBAL = per DuckDB instance,
    # so this one SET covers every per-thread cursor derived from `con`.
    #
    # Belt-and-braces, not the load-bearing fix: shredding is only WRITTEN when
    # `storage_compatibility_version` is v1.5.0+, and DuckDB defaults to v0.10.2,
    # which nothing here raises. This keeps shredding off if that ever changes.
    con.execute(
        "SET geometry_minimum_shredding_size = "
        f"{int(deployment.storage.geometry_shredding_min_rows)}"
    )


def _load_spatial(con: duckdb.DuckDBPyConnection) -> None:
    """Install + load the spatial extension on every fresh connection."""
    con.execute("INSTALL spatial;")
    con.execute("LOAD spatial;")


def open_connection(
    path: Path,
    *,
    deployment: DeploymentConfig,
    read_only: bool = False,
) -> duckdb.DuckDBPyConnection:
    """Open the DuckDB file at ``path`` and prepare it.

    Creates parent directories if missing. The deployment config
    drives pragma defaults; the spatial extension is loaded
    unconditionally because every per-project DB stores GEOMETRY.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        con = duckdb.connect(str(path), read_only=read_only)
    except duckdb.IOException as exc:
        # A conflicting single-writer lock (another — or an orphaned — process
        # holds the DB). Surface as a typed, retryable 409 instead of a raw 500;
        # the startup reaper clears orphans, so this is normally a sub-second
        # transient. Re-raise any other IOException unchanged.
        if "lock" in str(exc).lower():
            raise DbLockedError(
                f"project database at {path} is locked by another process "
                "(an apply is in progress or just finished); retry shortly.",
                context={"path": str(path)},
            ) from exc
        raise
    _load_spatial(con)
    _apply_pragmas(con, deployment=deployment)
    return con


def open_in_memory(*, deployment: DeploymentConfig) -> duckdb.DuckDBPyConnection:
    """Open an ephemeral in-memory DuckDB (used by tests + the migration runner)."""
    con = duckdb.connect(":memory:")
    _load_spatial(con)
    _apply_pragmas(con, deployment=deployment)
    return con
