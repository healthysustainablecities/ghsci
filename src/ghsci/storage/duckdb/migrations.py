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

from pathlib import Path
from typing import Any

import duckdb

from ghsci.storage._migrations import (
    Migration,
    MigrationChecksumMismatch,
    MigrationError,
    discover_migrations,
)
from ghsci.storage.duckdb.transactions import atomic

# Discovery, the checksum and the drift exception moved to the backend-neutral
# ``storage/_migrations`` when the SQLite control plane landed (ADR 0003). They
# are re-exported here because ``MigrationChecksumMismatch`` is caught by class
# identity across the codebase, and because every existing import site names
# this module.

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

        # Validate all known checksums before executing anything. Otherwise an
        # early new migration could commit before drift in a later file is
        # discovered.
        for migration in migrations:
            if migration.id in applied and applied[migration.id] != migration.checksum:
                raise MigrationChecksumMismatch(
                    migration_id=migration.id,
                    applied_checksum=applied[migration.id],
                    file_checksum=migration.checksum,
                )

        pending = [migration for migration in migrations if migration.id not in applied]
        if not pending:
            return []

        # A pristine database is bootstrap, not an upgrade. Apply the complete
        # schema atomically so a late failure cannot leave a half-built DB.
        if not applied:
            with atomic(self._con):
                for migration in pending:
                    self._apply_one(migration)
                    newly_applied.append(migration)
            return newly_applied

        for migration in pending:
            self._apply_one(migration)
            newly_applied.append(migration)

        return newly_applied

    def _apply_one(self, migration: Migration) -> None:
        """Apply one body and ledger row in the caller's transaction."""

        with atomic(self._con):
            self._con.execute(migration.sql)
            self._con.execute(
                "INSERT INTO _migration (id, checksum) VALUES (?, ?)",
                [migration.id, migration.checksum],
            )


__all__ = [
    "Migration",
    "MigrationChecksumMismatch",
    "MigrationError",
    "MigrationRunner",
    "discover_migrations",
]
