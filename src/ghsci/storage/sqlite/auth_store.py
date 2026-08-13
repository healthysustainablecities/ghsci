"""The identity-store handle — ``data/auth.sqlite`` behind a bounded pool.

The identity analogue of ``SqliteControlPlane`` (backend.py), with one
deliberate structural difference (21_MULTI_USER.md §4.2): **not** a single
shared connection. One connection would forfeit WAL's independent-reader
snapshots and let a read accidentally join another thread's open transaction;
the auth hot path is a per-request session lookup that must never queue
behind an unrelated write. So: one dedicated connection applies migrations at
startup and closes; a small fixed pool serves requests after that.

Failure is **503, never 401**: pool exhaustion or an unreachable file raises
``AuthStoreUnavailableError``, which the API layer maps to ``auth_unavailable``
— an operator must be able to tell "identity store down" from "wrong
password".

The file is pre-created ``0600`` with ownership verified before SQLite ever
touches it; the WAL/SHM sidecars inherit the database file's mode.
"""

from __future__ import annotations

import os
import queue
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ghsci.settings import DeploymentConfig
from ghsci.storage._migrations import MigrationError
from ghsci.storage.interfaces.identity import AuthStoreUnavailableError
from ghsci.storage.sqlite.connection import close_connection, open_connection
from ghsci.storage.sqlite.migrations import MigrationRunner
from ghsci.storage.sqlite.repositories.identity import SqliteIdentityRepository

# parents[2] is the ``ghsci`` package: this file is ghsci/storage/sqlite/auth_store.py.
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
AUTH_MIGRATIONS = _PACKAGE_ROOT / "migrations" / "v1" / "auth"

_POOL_SIZE = 4
_CHECKOUT_TIMEOUT_S = 5.0


def default_auth_db_path(deployment: DeploymentConfig) -> Path:
    """Where identity lives for ``deployment`` — beside, never inside, the
    resettable stores (§3 D1)."""

    configured = deployment.storage.auth_db_path
    if configured is not None:
        return Path(configured)
    return Path(deployment.storage.data_dir) / "auth.sqlite"


def _prepare_database_file(path: Path) -> None:
    """Create-or-verify the file with owner-only permissions.

    ``os.open`` with mode 0600 beats a post-hoc chmod: there is no window in
    which the file exists group/world-readable. An existing file owned by a
    different uid fails closed — a root-owned or foreign ``auth.sqlite`` is a
    deployment mistake to surface, not adopt.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    stat = path.stat()
    if stat.st_uid != os.geteuid():
        raise MigrationError(
            f"{path} is owned by uid {stat.st_uid}, not the service uid "
            f"{os.geteuid()} — refusing to open the identity store"
        )
    # An existing file keeps whatever mode it had; pin it down.
    os.chmod(path, 0o600)


class AuthStore:
    """Bounded-pool handle over the identity database."""

    def __init__(
        self,
        path: Path | str,
        *,
        pool_size: int = _POOL_SIZE,
        checkout_timeout_s: float = _CHECKOUT_TIMEOUT_S,
    ) -> None:
        self._path = Path(path)
        self._checkout_timeout_s = checkout_timeout_s
        if not AUTH_MIGRATIONS.is_dir():
            # discover_migrations returns [] for a missing directory, which
            # would surface much later as "no such table". Fail where the
            # cause is visible — and note the packaging trap: this directory
            # ships only because pyproject's package-data lists auth/*.sql.
            raise MigrationError(
                f"identity migrations directory not found: {AUTH_MIGRATIONS}"
            )
        _prepare_database_file(self._path)

        # Migrations run on a dedicated connection that closes before the
        # pool opens — DDL never shares a connection with request traffic.
        migration_con = open_connection(self._path)
        try:
            applied = MigrationRunner(migration_con).apply_directory(AUTH_MIGRATIONS)
            if not applied and not self._has_baseline(migration_con):
                raise MigrationError(
                    f"no migrations applied from {AUTH_MIGRATIONS} and the "
                    "identity schema is absent"
                )
        finally:
            close_connection(migration_con)

        self._pool: queue.LifoQueue[sqlite3.Connection] = queue.LifoQueue(
            maxsize=pool_size
        )
        for _ in range(pool_size):
            self._pool.put(open_connection(self._path))
        self._closed = False

    @classmethod
    def for_deployment(cls, deployment: DeploymentConfig) -> AuthStore:
        return cls(default_auth_db_path(deployment))

    @property
    def path(self) -> Path:
        return self._path

    @staticmethod
    def _has_baseline(con: sqlite3.Connection) -> bool:
        row = con.execute(
            "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = ?",
            ("auth_user",),
        ).fetchone()
        return bool(row[0])

    @contextmanager
    def repository(self) -> Iterator[SqliteIdentityRepository]:
        """Check a connection out of the pool for the duration of the block.

        The repository instance is scoped to the block — holding one past it
        would use a connection another request now owns.
        """

        if self._closed:
            raise AuthStoreUnavailableError("identity store is closed")
        try:
            con = self._pool.get(timeout=self._checkout_timeout_s)
        except queue.Empty as exc:
            raise AuthStoreUnavailableError(
                "identity store connection pool exhausted"
            ) from exc
        try:
            yield SqliteIdentityRepository(con)
        finally:
            self._pool.put(con)

    def integrity_check(self) -> list[str]:
        """SQLite's own consistency checks; empty list means healthy."""

        with self.repository() as repo:
            con = repo._con  # noqa: SLF001 - the store owns its repositories
            problems: list[str] = [
                f"foreign_key_check: {tuple(row)}"
                for row in con.execute("PRAGMA foreign_key_check").fetchall()
            ]
            problems += [
                f"integrity_check: {row[0]}"
                for row in con.execute("PRAGMA integrity_check").fetchall()
                if row[0] != "ok"
            ]
            return problems

    def close(self) -> None:
        """Drain and close every pooled connection (lifespan shutdown)."""

        self._closed = True
        while True:
            try:
                con = self._pool.get_nowait()
            except queue.Empty:
                return
            close_connection(con)


__all__ = ["AUTH_MIGRATIONS", "AuthStore", "default_auth_db_path"]
