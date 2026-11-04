"""DuckDB connection lifecycle.

Per ``docs/architecture/02_DATABASE_ARCHITECTURE.md`` "DuckDB
requirements (v1)": every freshly-opened DuckDB connection must:

* ``INSTALL spatial; LOAD spatial;`` — the spatial extension is
  mandatory for ``GEOMETRY`` columns and R-tree indexes.
* Apply ``PRAGMA threads`` and ``PRAGMA memory_limit`` from
  ``DeploymentConfig.executor`` so DuckDB's internal parallelism
  and per-query memory use match the deployment's executor budget.

Canonical database connections are opened here; backends consume the resulting
connection. Temporary analytical sessions live in ``spatial_session`` and the
bounded OSM reader, using the same native serialization/resource policy.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import duckdb

from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb.transactions import serialization_lock
from ghsci.storage.errors import (
    DatabaseInvalidatedError,
    DbConnectionClosedError,
    DbLockedError,
)
from ghsci.storage.project_lease import ProjectDbBusy, ProjectDbLease, probe

_log = logging.getLogger("ghsci.storage.duckdb.connection")

__all__ = [
    "classify_duckdb_error",
    "fatal_subtype",
    "open_connection",
    "open_in_memory",
    "open_project_connection",
    "preinstall_spatial",
]

# The storage version of every file GHSCI creates, the one 1.5 wrote. A file at
# DuckDB 2.0's default (`latest`, storage version 69) cannot be opened by 1.5.x, and
# `deploy/switch.sh --rollback` flips the application and restores no database, so
# that default would strand each project created or compacted after a deploy.
# It is a setting of the open: `SET` afterwards leaves the file's version alone,
# and a second open of one path with a different config is refused, so every
# open of a project file goes through `open_connection`.
_STORAGE_VERSION = "v0.10.2"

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
    "rtree_index_replay": "requires a flat vector",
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
) -> Literal["invalidated", "locked", "closed", "ordinary"]:
    """Triage a failure from any DuckDB statement.

    ``"invalidated"`` — the instance is dead and the connection must be poisoned.
    ``"locked"`` — the transient single-writer conflict; safe to retry on a fresh
    connection. ``"closed"`` — the database was closed out from under this
    statement, which here means ownership was handed to an apply worker while the
    read was in flight; transient in exactly the same way as ``"locked"`` and
    explicitly NOT a reason to poison anything, because the close was deliberate.
    ``"ordinary"`` — constraint violation, bad SQL, a Python bug: the transaction
    rolls back and the connection stays usable.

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
        if isinstance(
            current,
            duckdb.FatalException | duckdb.InternalException | DatabaseInvalidatedError,
        ):
            # InternalException means DuckDB detected its own invariant broken.
            # DuckDB's contract is that the instance must be restarted, and the
            # observed consequence is worse than a dead connection: a spatial
            # RTree that fails inside ``ApplyBufferedReplays`` leaves the index
            # lock held, so the NEXT statement against that table blocks
            # forever. Measured 2026-08-18 on a project database left mid-write
            # by a hard kill — the worker hung for the full 7200 s ceiling, then
            # ignored SIGTERM because it was wedged in native code. Classifying
            # it here is what turns that hang into a fast, typed failure that
            # stops the run before a second statement touches the table.
            return "invalidated"
        if any(marker in str(current).lower() for marker in _INVALIDATED_MARKERS):
            return "invalidated"
    for current in chain:
        if isinstance(current, DbLockedError):
            return "locked"
        if isinstance(current, duckdb.IOException) and "lock" in str(current).lower():
            return "locked"
    # Below "locked" and above "ordinary". A handover closes the instance while
    # reads may still be executing on per-thread cursors; verified on 1.5.5, those
    # raise ConnectionException("Connection already closed!"), which matched none
    # of the above and so escaped as an unclassified 500 to whoever was looking at
    # the map at that instant. It is the most transient failure we have — the
    # right answer arrives on the next request — so it must never be a 500 and
    # must never poison the instance.
    for current in chain:
        if isinstance(current, DbConnectionClosedError):
            return "closed"
        if isinstance(current, duckdb.ConnectionException) or (
            "connection already closed" in str(current).lower()
        ):
            return "closed"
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


# DuckDB names the process holding a file it refused us, which turns "locked by
# another process" into something an operator can act on. Verified against 1.5.5:
#
#   Could not set lock on file "<path>": Conflicting lock is held in
#   <process path> (PID <n>) by user <u>. See also https://duckdb.org/...
#
# The older form omitted the parentheses, and a future one may change again, so
# both patterns are optional and the whole thing is best-effort.
_LOCK_PID_RE = re.compile(r"\(PID\s+(\d+)\)|PID\s+(\d+)", re.IGNORECASE)
_LOCK_PROCESS_RE = re.compile(r"held in\s+(.+?)\s*(?:\(PID|$)", re.IGNORECASE)


def _parse_lock_holder(message: str) -> dict[str, Any]:
    """Pull the holder out of a DuckDB lock message. Never raises.

    Diagnostics only, and unrecognised text yields ``{}`` rather than a guess: a
    message we cannot parse must degrade to the behaviour we had before we tried,
    never to a wrong PID in an incident record.
    """
    try:
        found: dict[str, Any] = {}
        pid_match = _LOCK_PID_RE.search(message)
        if pid_match:
            digits = pid_match.group(1) or pid_match.group(2)
            if digits:
                found["holder_pid"] = int(digits)
        process_match = _LOCK_PROCESS_RE.search(message)
        if process_match:
            found["holder_process"] = process_match.group(1).strip()
    except Exception:  # noqa: BLE001 - a diagnostic must never break the error path
        return {}
    return found


def preinstall_spatial() -> None:
    """Fetch the spatial extension once, before any database is held.

    ``_load_spatial`` LOADs a cached binary, installing only when missing.
    The FIRST install is an HTTP download bounded by DuckDB's
    ``http_timeout`` (30s by default) — and it happens *inside* the ownership
    lease, since the extension is loaded on the connection we just opened. Thirty
    seconds of holding a project database while waiting on a network fetch would
    blow through every other actor's retry budget and look exactly like a stuck
    worker.

    Doing it here, against an in-memory database at startup, moves that cost to a
    moment when nothing is held. Best-effort: if it fails (offline, and the
    extension genuinely missing) the per-connection install will raise later with
    the real error, in context. Nothing is worth failing startup over that a
    working cache makes a no-op.
    """
    try:
        with serialization_lock():
            con = duckdb.connect(":memory:")
            try:
                con.execute("INSTALL spatial;")
            finally:
                con.close()
    except Exception:  # noqa: BLE001 - a warm cache is an optimisation, not a gate
        _log.warning(
            "could not pre-install the DuckDB spatial extension; the first "
            "database open will fetch it while holding its lease",
            exc_info=True,
        )


def _apply_pragmas(
    con: duckdb.DuckDBPyConnection, *, deployment: DeploymentConfig
) -> None:
    """Apply pragma defaults from ``DeploymentConfig.executor``."""

    # UTC, unconditionally. DuckDB converts an aware datetime to the SESSION time
    # zone on write and returns it naive, so on a host at UTC+2 a value written as
    # `datetime.now(UTC)` came back two hours later with no tzinfo to show it had
    # moved. Not merely a lost zone — a shifted INSTANT, and one that made the same
    # data differ between a laptop and a UTC server.
    #
    # Set here because this function is the single funnel for every connection
    # GHSCI opens, and the scope is the DuckDB instance, so it covers every
    # per-thread cursor derived from `con`.
    #
    # `SET TimeZone` rather than a TIMESTAMPTZ column type: DuckDB's TIMESTAMPTZ →
    # Python conversion requires `pytz`, which is not a dependency, and changing
    # the column type would need a migration of every existing project database.
    # This needs neither and fixes the instant, which was the actual defect.
    #
    # GLOBAL is load-bearing. A plain `SET TimeZone` is SESSION-scoped and does not
    # reach a cursor derived from this connection — which is the path every write
    # actually takes, so the session form left the two-hour shift completely intact
    # while looking like a fix. Measured: session form shift=2:00:00, GLOBAL form
    # shift=0:00:00, through `con.cursor()`.
    con.execute("SET GLOBAL TimeZone = 'UTC'")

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
    # `storage_compatibility_version` is v1.5.0+, and `_STORAGE_VERSION` is below
    # that. This keeps shredding off if that ever changes.
    con.execute(
        "SET geometry_minimum_shredding_size = "
        f"{int(deployment.storage.geometry_shredding_min_rows)}"
    )


def _load_spatial(con: Any) -> None:
    """Load cached spatial; retain first-use installation for standalone users.

    Production should preinstall before opening workers. Only a missing binary
    triggers installation: ABI, configuration and other load errors propagate.

    Every geometry GHSCI holds is (x, y), so the axis order is declared here,
    where every spatial connection passes: DuckDB 2.0 refuses an axis-sensitive
    statement (a GDAL COPY with an SRS) until it is. GLOBAL is load-bearing, as
    for ``TimeZone`` above: a plain ``SET`` does not reach the per-thread
    cursors every statement runs on.
    """
    try:
        con.execute("LOAD spatial;")
    except duckdb.IOException as exc:
        if "not found" not in str(exc).lower():
            raise
        con.execute("INSTALL spatial;")
        con.execute("LOAD spatial;")
    con.execute("SET GLOBAL geometry_always_xy = true;")


def open_connection(
    path: Path,
    *,
    deployment: DeploymentConfig,
) -> duckdb.DuckDBPyConnection:
    """Open the DuckDB file at ``path`` and prepare it.

    Creates parent directories if missing. The deployment config
    drives pragma defaults; the spatial extension is loaded
    unconditionally because every per-project DB stores GEOMETRY.

    This is the global database's opener. **Per-project databases must go through
    :func:`open_project_connection`**, which additionally takes the ownership lease
    that keeps the API and the apply worker off each other's file.

    There is deliberately no ``read_only`` parameter. It reads like an escape hatch
    and is not one: DuckDB refuses a read-only open just as firmly while another
    process holds the file read-write (verified on 1.5.5), so it cannot buy
    concurrent access and would only invite a future "fix" that does nothing.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        con = duckdb.connect(
            str(path), config={"storage_compatibility_version": _STORAGE_VERSION}
        )
    except duckdb.IOException as exc:
        # A conflicting single-writer lock (another — or an orphaned — process
        # holds the DB). Surface as a typed, retryable 409 instead of a raw 500,
        # naming the holder so this is diagnosable rather than merely reported.
        # Re-raise any other IOException unchanged.
        message = str(exc)
        if "lock" in message.lower():
            holder = _parse_lock_holder(message)
            described = (
                f" (PID {holder['holder_pid']})" if "holder_pid" in holder else ""
            )
            raise DbLockedError(
                f"database at {path} is locked by another process{described}; "
                "retry shortly.",
                context={"path": str(path), **holder},
            ) from exc
        raise
    _load_spatial(con)
    _apply_pragmas(con, deployment=deployment)
    return con


def open_project_connection(
    path: Path,
    *,
    deployment: DeploymentConfig,
    role: Literal["api", "worker", "maintenance"],
) -> tuple[duckdb.DuckDBPyConnection, ProjectDbLease]:
    """The only sanctioned way to open a per-project DuckDB file.

    Returns the connection **and** the lease guarding it, so a caller cannot end up
    holding one without the other — the reason this returns a pair rather than
    taking the lease invisibly. Whoever gets the connection owns the release.

    The ordering is the part callers must not be trusted to reproduce:

    1. respect the launcher's handoff claim, so a read arriving in the moment
       between "the API let go" and "the worker opened it" waits its turn instead
       of taking the file and killing the ingest. Skipped for ``role="worker"``:
       the launcher holds that claim *on behalf of* this worker and passed it down
       by descriptor inheritance, so the worker would otherwise block on itself;
    2. take the owner lease, non-blocking;
    3. only then ``duckdb.connect``;
    4. on any failure after (2), release the lease before propagating — a lease
       leaked here would wedge the project until the process exits.

    Raises ``ProjectDbBusy`` before touching DuckDB when the project is claimed,
    and ``DbLockedError`` if DuckDB itself refuses (a pre-existing orphan that
    holds the file but no lease of ours).
    """
    if role != "worker":
        claimed = probe(path)
        if claimed is not None:
            raise ProjectDbBusy(
                f"project database at {path} is {claimed.describe()}",
                holder=claimed,
            )

    lease = ProjectDbLease(path, role=role)
    lease.acquire()
    try:
        con = open_connection(path, deployment=deployment)
    except BaseException:
        lease.release()
        raise
    return con, lease


def open_in_memory(*, deployment: DeploymentConfig) -> duckdb.DuckDBPyConnection:
    """Open an ephemeral in-memory DuckDB (used by tests + the migration runner)."""
    con = duckdb.connect(":memory:")
    _load_spatial(con)
    _apply_pragmas(con, deployment=deployment)
    return con
