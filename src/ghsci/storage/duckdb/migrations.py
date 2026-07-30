"""SQL migration runner for the v1 schema.

Per ``docs/architecture/02_DATABASE_ARCHITECTURE.md`` "Migration
posture":

* Forward-only, additive within a major version.
* Tracked in a ``_migration`` table per DB (``id``, ``applied_at``,
  ``checksum``).
* Idempotent — re-running on a populated DB is a no-op.
* Schema-qualified table names everywhere.
* Geometry columns in EPSG:4326 unless explicitly otherwise.
* ``INSTALL spatial; LOAD spatial;`` before any migration that
  references ``GEOMETRY`` columns or R-tree indexes.

The runner refuses to re-apply a migration whose checksum has
changed — a known migration with a different file body is treated as
drift, not a fresh migration. Recovery is to author a new migration
with a higher number that performs the additive change.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from ghsci.storage.duckdb.transactions import atomic

# --- Errors ----------------------------------------------------------


class MigrationError(Exception):
    """Base for migration-runner failures."""


class MigrationChecksumMismatch(MigrationError):
    """A migration file's checksum changed since it was applied.

    Recovery: the migration is already in production. Author a new
    migration that performs the additive change you intended.
    """

    def __init__(
        self,
        *,
        migration_id: str,
        applied_checksum: str,
        file_checksum: str,
    ) -> None:
        super().__init__(
            f"checksum drift on already-applied migration {migration_id!r}: "
            f"applied={applied_checksum} file={file_checksum}"
        )
        self.migration_id = migration_id
        self.applied_checksum = applied_checksum
        self.file_checksum = file_checksum


# --- Data ------------------------------------------------------------


@dataclass(frozen=True)
class Migration:
    """One ``.sql`` file resolved from disk."""

    id: str  # filename (e.g. ``0001_orchestration.sql``)
    path: Path
    sql: str
    checksum: str  # sha256 of the raw bytes


def _checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def discover_migrations(directory: Path) -> list[Migration]:
    """Return ``.sql`` files in lexical order, hashed for drift detection."""

    if not directory.exists():
        return []
    items: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        items.append(
            Migration(id=path.name, path=path, sql=text, checksum=_checksum(text))
        )
    return items


# --- Runner ----------------------------------------------------------


class MigrationRunner:
    """Apply ``.sql`` migrations to a DuckDB connection.

    Owns the ``_migration`` tracking table on the target DB. The
    spatial extension is installed + loaded once at runner construction
    so spatial DDL in any migration body resolves cleanly.
    """

    _TRACK_TABLE_DDL = """
        CREATE TABLE IF NOT EXISTS _migration (
            id          TEXT      PRIMARY KEY,
            applied_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            checksum    TEXT      NOT NULL
        );
    """

    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        *,
        load_spatial: bool = True,
    ) -> None:
        self._con: duckdb.DuckDBPyConnection = connection
        if load_spatial:
            self._con.execute("INSTALL spatial;")
            self._con.execute("LOAD spatial;")
        self._con.execute(self._TRACK_TABLE_DDL)

    def applied(self) -> dict[str, str]:
        """Return ``{migration_id: applied_checksum}`` for already-applied rows."""

        rows: list[Any] = self._con.execute(
            "SELECT id, checksum FROM _migration"
        ).fetchall()
        return {row[0]: row[1] for row in rows}

    def apply_directory(self, directory: Path) -> list[Migration]:
        """Apply every ``.sql`` file in ``directory``, lexical order.

        Returns the list of *newly applied* migrations (already-applied
        files are skipped). Raises ``MigrationChecksumMismatch`` if any
        already-applied migration's file body has changed.
        """

        return self.apply_migrations(discover_migrations(directory))

    def apply_migrations(self, migrations: list[Migration]) -> list[Migration]:
        applied = self.applied()
        newly_applied: list[Migration] = []

        for migration in migrations:
            if migration.id in applied:
                if applied[migration.id] != migration.checksum:
                    raise MigrationChecksumMismatch(
                        migration_id=migration.id,
                        applied_checksum=applied[migration.id],
                        file_checksum=migration.checksum,
                    )
                continue

            # Uses the shared ``atomic()`` rather than hand-rolled
            # BEGIN/COMMIT/ROLLBACK. The old shape did
            # ``except Exception: self._con.execute("ROLLBACK"); raise`` — and if
            # that ROLLBACK itself raised (exactly what happens on an invalidated
            # instance) it REPLACED the migration's real failure. Migrations run
            # at every project open, so that error is the first thing an operator
            # sees and was the least useful one available.
            with atomic(self._con):
                self._con.execute(migration.sql)
                self._con.execute(
                    "INSERT INTO _migration (id, checksum) VALUES (?, ?)",
                    [migration.id, migration.checksum],
                )
            newly_applied.append(migration)

        return newly_applied
