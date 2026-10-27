"""The map tile cache: one SQLite database of baseline MVT tiles.

It replaces cachelib's ``FileSystemCache`` for the ``map_tiles`` namespace
(``ghsci.caching``). That cache keeps one pickled file per entry and prunes
inside ``set``: once it holds ``threshold`` entries, every write lists the
directory and opens every entry in it, twice — 20-30 ms a write at the
1024-entry default, and the tile route made it on the event loop. Here a
write and the eviction it causes are one short transaction:

* **Bytes in, bytes out.** The key is the route's digest of the project, build
  generation, layer, tile and result set; the value is the tile exactly as
  served, an empty tile as ``b""``. Nothing is pickled, so nothing read back
  from a shared directory is ever executed.
* **Two bounds, least recently used first.** An entry cap (the namespace's
  ``threshold``; 0 is none) and a byte budget (``max_bytes``). A write past
  either deletes the least recently used tiles in its own transaction, against
  counters that triggers keep, so the check is a one-row read. An expired tile
  reads as a miss: the route's recompute replaces it, and one nobody asks for
  again is soon the least recently used.
* **A read never waits.** WAL mode lets a read see the last committed state
  while a writer, in this process or another, evicts. A read does not write
  either: the use it records for LRU is queued in memory and applied by this
  process's next write, so a hit takes no lock. Across processes LRU is
  therefore approximate — one process's reads reach the order when it next
  writes.
* **Several processes, one file.** ``BEGIN IMMEDIATE`` and a busy timeout
  serialize writers across processes; one lock serializes them within one.
* **No fsync on the write path.** ``synchronous = NORMAL`` makes a commit an
  append to the WAL; the checkpoint that syncs it into the database runs on a
  thread of its own every ``_CHECKPOINT_EVERY_WRITES`` writes.
* **Fail-open.** A locked, corrupt or missing database is a miss (``get``
  returns ``None``, ``set`` returns ``False``), logged at most once a minute. A
  connection that failed is discarded, and every connection is closed once the
  file is deleted or replaced under the store (Clear downloads empties the
  cache directory while the API runs), so the next write starts a new file and
  the old one's space is freed without a restart.

The calls block; the tile route makes them on worker threads. This lives in
the SQLite package because ``import sqlite3`` is confined here (ADR 0003). It
shares nothing else with the control plane: its own file, its own pragmas,
and contents that are safe to delete.
"""

from __future__ import annotations

import logging
import os
import queue
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ghsci.caching import Cache, fail_open, get_cache
from ghsci.storage.sqlite.connection import close_connection, is_lock_error
from ghsci.storage.sqlite.transaction import atomic

if TYPE_CHECKING:
    from ghsci.settings.deployment import DeploymentConfig

_LOG = logging.getLogger(__name__)

_SCHEMA_VERSION = 1
_SCHEMA = (
    """
    CREATE TABLE tiles (
        id INTEGER PRIMARY KEY,
        key TEXT NOT NULL UNIQUE,
        value BLOB NOT NULL,
        size INTEGER NOT NULL,
        expires_at REAL,
        accessed_at REAL NOT NULL
    )
    """,
    # Covering: choosing victims reads the index alone, never a tile's pages.
    "CREATE INDEX tiles_by_access ON tiles (accessed_at, size)",
    """
    CREATE TABLE tile_cache_usage (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        entries INTEGER NOT NULL,
        bytes INTEGER NOT NULL
    )
    """,
    "INSERT INTO tile_cache_usage (id, entries, bytes) VALUES (1, 0, 0)",
    """
    CREATE TRIGGER tiles_counted_in AFTER INSERT ON tiles BEGIN
        UPDATE tile_cache_usage SET entries = entries + 1, bytes = bytes + NEW.size;
    END
    """,
    """
    CREATE TRIGGER tiles_counted_out AFTER DELETE ON tiles BEGIN
        UPDATE tile_cache_usage SET entries = entries - 1, bytes = bytes - OLD.size;
    END
    """,
    """
    CREATE TRIGGER tiles_recounted AFTER UPDATE OF size ON tiles BEGIN
        UPDATE tile_cache_usage SET bytes = bytes - OLD.size + NEW.size;
    END
    """,
)

_UPSERT = (
    "INSERT INTO tiles (key, value, size, expires_at, accessed_at) "
    "VALUES (?, ?, ?, ?, ?) "
    "ON CONFLICT (key) DO UPDATE SET value = excluded.value, size = excluded.size, "
    "expires_at = excluded.expires_at, accessed_at = excluded.accessed_at"
)

# The checkpoint thread keeps the WAL to about 16 MB at 220 KB tiles. The
# autocheckpoint (in 4 KiB pages: 64 MiB) is only the bound should that thread
# ever fall behind, and the size limit hands the disk back after a burst.
_CHECKPOINT_EVERY_WRITES = 64
_AUTOCHECKPOINT_PAGES = 16_384
_WAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024

# A read records a use only when the last one recorded is older than this, so a
# tile read many times a second queues one update, not one per read.
_TOUCH_RESOLUTION_S = 10.0
_MAX_PENDING_TOUCHES = 4_096
_EVICTION_BATCH = 8
_MAX_IDLE_READERS = 8
_WARN_EVERY_S = 60.0


@dataclass(frozen=True)
class TileStoreUsage:
    entries: int
    bytes: int


class SqliteTileStore:
    """A bounded, shared, fail-open store of tile bytes (see the module).

    Satisfies ``ghsci.caching.Cache``. Thread-safe; a forked child gets misses
    rather than its parent's connections.
    """

    def __init__(
        self,
        path: Path,
        *,
        max_entries: int,
        max_bytes: int,
        ttl_s: int,
        read_timeout_s: float = 0.1,
        write_timeout_s: float = 0.25,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._path = path
        self._max_entries = max_entries
        self._max_bytes = max_bytes
        self._ttl_s = ttl_s
        self._read_timeout_s = read_timeout_s
        self._write_timeout_s = write_timeout_s
        self._clock = clock
        self._pid = os.getpid()
        self._closed = False
        # The (device, inode) of the database file the connections are open on.
        # A reader carries the generation it was opened in; letting go of the
        # file starts a new one, so no reader outlives it.
        self._file: tuple[int, int] | None = None
        self._generation = 0
        self._readers: queue.SimpleQueue[tuple[int, sqlite3.Connection]] = (
            queue.SimpleQueue()
        )
        self._writer: sqlite3.Connection | None = None
        self._write_lock = threading.Lock()
        self._writes_since_checkpoint = 0
        self._checkpointing = threading.Lock()
        self._touch_lock = threading.Lock()
        self._touched: dict[str, float] = {}
        self._next_warning = 0.0
        try:
            with self._write_lock:
                self._writer_connection()
        except (sqlite3.Error, OSError) as exc:
            self._warn("open", exc)

    # -- the Cache protocol ------------------------------------------------

    def get(self, key: str) -> bytes | None:
        row = self._read_one(
            "SELECT value, expires_at, accessed_at FROM tiles WHERE key = ?", (key,)
        )
        if row is None:
            return None
        value, expires_at, accessed_at = row
        now = self._clock()
        if expires_at is not None and expires_at <= now:
            return None
        if now - accessed_at >= _TOUCH_RESOLUTION_S:
            with self._touch_lock:
                if key in self._touched or len(self._touched) < _MAX_PENDING_TOUCHES:
                    self._touched[key] = now
        tile: bytes = value
        return tile

    def set(self, key: str, value: Any, timeout: int | None = None) -> bool:
        """Store ``value`` for ``timeout`` seconds (the namespace's TTL when
        ``None``, forever when 0, as in cachelib)."""
        if not isinstance(value, bytes):
            raise TypeError(f"the tile store holds bytes, not {type(value).__name__}")
        if os.getpid() != self._pid or len(value) > self._max_bytes:
            return False
        ttl_s = self._ttl_s if timeout is None else timeout
        with self._write_lock:
            if self._closed:
                return False
            if self._file is not None and self._file_moved():
                self._let_go()
            now = self._clock()
            with self._touch_lock:
                touched, self._touched = self._touched, {}
            try:
                con = self._writer_connection()
                with atomic(con):
                    con.executemany(
                        "UPDATE tiles SET accessed_at = ? "
                        "WHERE key = ? AND accessed_at < ?",
                        [(at, k, at) for k, at in touched.items()],
                    )
                    con.execute(
                        _UPSERT,
                        (key, value, len(value), now + ttl_s if ttl_s else None, now),
                    )
                    self._evict(con)
            except (sqlite3.Error, OSError) as exc:
                # A lock timeout leaves a healthy connection; anything else
                # may not have, and the next write opens a fresh one.
                if not (isinstance(exc, sqlite3.Error) and is_lock_error(exc)):
                    self._drop_writer()
                self._warn("write", exc)
                return False
            self._writes_since_checkpoint += 1
            if self._writes_since_checkpoint >= _CHECKPOINT_EVERY_WRITES:
                self._start_checkpoint()
        return True

    # -- everything else -----------------------------------------------------

    def usage(self) -> TileStoreUsage | None:
        """What the store holds now, or ``None`` when it can't be read."""
        row = self._read_one("SELECT entries, bytes FROM tile_cache_usage")
        return TileStoreUsage(entries=row[0], bytes=row[1]) if row else None

    def close(self) -> None:
        """Close every connection this process holds. Idempotent."""
        if os.getpid() != self._pid:
            return
        with self._write_lock:
            self._closed = True
            self._let_go()
        # Let a checkpoint in flight finish rather than close under it.
        if self._checkpointing.acquire(timeout=5):
            self._checkpointing.release()

    def _read_one(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        """The first row of a read on a pooled reader; ``None`` for no row and
        for a read that failed, whose connection is discarded."""
        if self._closed or os.getpid() != self._pid:
            return None
        if self._file_moved():
            # Until this process's next write opens the file again (and makes
            # it, if it is gone), every read is a miss. Letting go needs the
            # write lock; a read never waits for it — the write holding it lets
            # go itself.
            if self._file is not None and self._write_lock.acquire(blocking=False):
                try:
                    if self._file is not None and self._file_moved():
                        self._let_go()
                finally:
                    self._write_lock.release()
            return None
        try:
            generation, con = self._reader()
        except (sqlite3.Error, OSError) as exc:
            self._warn("open", exc)
            return None
        try:
            row = con.execute(sql, params).fetchone()
        except sqlite3.Error as exc:
            con.close()
            self._warn("read", exc)
            return None
        self._release(generation, con)
        return row

    def _evict(self, con: sqlite3.Connection) -> None:
        entries, used = con.execute(
            "SELECT entries, bytes FROM tile_cache_usage"
        ).fetchone()
        while self._over(entries, used):
            victims = con.execute(
                "SELECT id, size FROM tiles ORDER BY accessed_at, id LIMIT ?",
                (_EVICTION_BATCH,),
            ).fetchall()
            if not victims:
                return
            for victim, size in victims:
                if not self._over(entries, used):
                    return
                con.execute("DELETE FROM tiles WHERE id = ?", (victim,))
                entries, used = entries - 1, used - size

    def _over(self, entries: int, used: int) -> bool:
        return (0 < self._max_entries < entries) or used > self._max_bytes

    def _file_moved(self) -> bool:
        """Whether the database file is gone, or another file now has its name,
        since this process opened it — Clear downloads, or an operator, deleted
        it. One ``stat``; cheap beside the read it guards."""
        try:
            found = os.stat(self._path)
        except OSError:
            return True
        return (found.st_dev, found.st_ino) != self._file

    def _let_go(self) -> None:
        """Close every connection to the file. Connections kept open on a
        deleted file would keep serving it, and keep its space, until the
        process restarted. Closing is safe even once another file has the name:
        SQLite neither checkpoints nor deletes the WAL of a database file that
        was moved or unlinked (``databaseIsUnmoved``), so a new file's WAL is
        never touched — verified across two processes. Under the write lock."""
        if self._file is not None and not self._closed:
            _LOG.info("map tile cache file %s was removed; starting afresh", self._path)
        self._drop_writer()
        self._file = None
        self._generation += 1
        while True:
            try:
                self._readers.get_nowait()[1].close()
            except queue.Empty:
                break

    def _connect(self, timeout_s: float) -> sqlite3.Connection:
        con = sqlite3.connect(
            self._path,
            timeout=timeout_s,
            isolation_level=None,
            check_same_thread=False,
        )
        try:
            # Durability the cache does not need is latency the route pays. In
            # WAL mode NORMAL cannot corrupt the database; a power cut loses at
            # most the last writes, and a lost tile is a miss.
            con.execute("PRAGMA synchronous = NORMAL")
            # Debian and Ubuntu build SQLite with secure_delete on, which zeroes
            # every page an evicted tile frees — a second write of each tile.
            # FAST zeroes only what is written anyway: a 220 KB write at the cap
            # measured 0.68 ms at p50 with it on, 0.40 ms with FAST.
            con.execute("PRAGMA secure_delete = FAST")
            con.execute(f"PRAGMA wal_autocheckpoint = {_AUTOCHECKPOINT_PAGES}")
        except BaseException:
            con.close()
            raise
        return con

    def _reader(self) -> tuple[int, sqlite3.Connection]:
        while True:
            try:
                generation, con = self._readers.get_nowait()
            except queue.Empty:
                break
            if generation == self._generation:
                return generation, con
            con.close()
        generation = self._generation
        con = self._connect(self._read_timeout_s)
        try:
            con.execute("PRAGMA query_only = ON")
        except BaseException:
            con.close()
            raise
        return generation, con

    def _release(self, generation: int, con: sqlite3.Connection) -> None:
        if (
            self._closed
            or generation != self._generation
            or self._readers.qsize() >= _MAX_IDLE_READERS
        ):
            con.close()
        else:
            self._readers.put((generation, con))

    def _writer_connection(self) -> sqlite3.Connection:
        """The writer, opened (and the file and schema made) on first use.
        Under the write lock."""
        if self._writer is not None:
            return self._writer
        self._path.parent.mkdir(parents=True, exist_ok=True)
        con = self._connect(self._write_timeout_s)
        try:
            mode = con.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            if mode != "wal":
                # A filesystem without shared memory (NFS, some mounts) keeps
                # the rollback journal: still correct, but a write then holds
                # off reads, which wait out their short timeout as misses.
                _LOG.warning(
                    "map tile cache at %s cannot use WAL (journal_mode %s); "
                    "reads will miss while a tile is being written",
                    self._path,
                    mode,
                )
            con.execute(f"PRAGMA journal_size_limit = {_WAL_SIZE_LIMIT_BYTES}")
            with atomic(con):
                if con.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION:
                    # Another layout, or none: the contents are disposable.
                    con.execute("DROP TABLE IF EXISTS tiles")
                    con.execute("DROP TABLE IF EXISTS tile_cache_usage")
                    for statement in _SCHEMA:
                        con.execute(statement)
                    con.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            opened = os.stat(self._path)
        except BaseException:
            close_connection(con)
            raise
        if (opened.st_dev, opened.st_ino) != self._file:
            # A different file from the one the pooled readers have open.
            self._generation += 1
            self._file = (opened.st_dev, opened.st_ino)
        self._writer = con
        return con

    def _drop_writer(self) -> None:
        if self._writer is not None:
            close_connection(self._writer)
            self._writer = None

    def _start_checkpoint(self) -> None:
        """Copy the WAL into the database on a thread of its own — the step
        that syncs to disk, kept off every write. Under the write lock."""
        if not self._checkpointing.acquire(blocking=False):
            return
        self._writes_since_checkpoint = 0

        def _checkpoint() -> None:
            try:
                if self._file_moved():
                    return  # connecting would make an empty file in its place
                con = self._connect(self._write_timeout_s)
                try:
                    # PASSIVE: copies what it can without waiting for readers or
                    # writers, so it never holds up either.
                    con.execute("PRAGMA wal_checkpoint(PASSIVE)")
                finally:
                    con.close()
            except sqlite3.Error as exc:
                self._warn("checkpoint", exc)
            finally:
                self._checkpointing.release()

        threading.Thread(
            target=_checkpoint, name="map-tile-cache-checkpoint", daemon=True
        ).start()

    def _warn(self, operation: str, exc: BaseException) -> None:
        now = time.monotonic()
        if now < self._next_warning:
            return
        self._next_warning = now + _WARN_EVERY_S
        _LOG.warning(
            "map tile cache %s failed (%s: %s) at %s; tiles are served without "
            "it meanwhile, and deleting the file resets it",
            operation,
            type(exc).__name__,
            exc,
            self._path,
        )


# What cachelib's `FileSystemCache` leaves in its directory: one file per entry
# named by the SHA-256 of its key (the entry count among them), and temporaries
# a crashed write left behind.
_CACHELIB_FILE = re.compile(r"[0-9a-f]{64}|.*\.__wz_cache")


def open_map_tile_cache(deployment: DeploymentConfig | None = None) -> Cache:
    """The ``map_tiles`` cache: this store for the namespace's ``file`` backend,
    else what ``get_cache`` gives (nothing with no deployment or caching off,
    memory otherwise). Built per call: the app owns one for its life and closes
    it at shutdown, which a shared memo would make unsafe.

    Opened here rather than in ``ghsci.caching``, which the indicator code
    reaches through the region loader: every module it reaches is part of every
    indicator's code identity, and a change to this store moves no result.

    Before this store, ``map_tiles`` was a ``FileSystemCache`` in the same
    directory. Its files are never read again, so the first open deletes them
    — matching only cachelib's names, in a directory cachelib documents as its
    own — instead of leaving up to the old cap's worth of tiles on disk.
    """
    if (
        deployment is None
        or not deployment.cache.enabled
        or deployment.cache.map_tiles.backend != "file"
    ):
        return get_cache("map_tiles", deployment)
    policy = deployment.cache.map_tiles
    directory = deployment.cache.dir_for("map_tiles")
    directory.mkdir(parents=True, exist_ok=True)
    removed = 0
    for path in directory.iterdir():
        if _CACHELIB_FILE.fullmatch(path.name) and path.is_file():
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    if removed:
        _LOG.info("removed %d files of the previous map tile cache", removed)
    store = SqliteTileStore(
        directory / "tiles.sqlite",
        max_entries=policy.threshold,
        max_bytes=policy.max_bytes,
        ttl_s=policy.ttl_s,
    )
    return fail_open(store, "map_tiles")


__all__ = ["SqliteTileStore", "TileStoreUsage", "open_map_tile_cache"]
