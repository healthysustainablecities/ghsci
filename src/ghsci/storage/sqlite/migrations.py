"""Migration runner for the SQLite control plane.

Same posture as the DuckDB runner — forward only, ``_migration`` ledger, drift
is an error — over the shared discovery and exception types in
:mod:`ghsci.storage._migrations`.

Two SQLite specifics:

* The body is **split into statements and executed one at a time**, rather than
  handed to ``executescript``. ``executescript`` issues an implicit COMMIT
  before it runs, which would silently discard the surrounding transaction and
  leave the body applied outside the unit that records it in the ledger — a
  half-applied migration that reports itself as never applied. The split uses
  ``sqlite3.complete_statement``, i.e. SQLite's own notion of statement
  termination, so semicolons inside string literals do not split a statement.
  (It *would* mis-split a ``CREATE TRIGGER … BEGIN … END;`` body. The control
  plane has no triggers; adding one means revisiting this.)
* The ledger's ``applied_at`` is written by the runner rather than defaulted by
  the database. ``CURRENT_TIMESTAMP`` in SQLite yields ``YYYY-MM-DD HH:MM:SS``,
  which is neither the ISO-8601 form nor the fixed width that
  :mod:`ghsci.storage.sqlite._serde` freezes for every other timestamp column.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from ghsci.storage._migrations import (
    Migration,
    MigrationChecksumMismatch,
    discover_migrations,
)
from ghsci.storage.sqlite._serde import to_timestamp_text
from ghsci.storage.sqlite.transaction import atomic, serialization_lock

_TRACK_TABLE_DDL = """
    CREATE TABLE IF NOT EXISTS _migration (
        id          TEXT NOT NULL PRIMARY KEY,
        applied_at  TEXT NOT NULL,
        checksum    TEXT NOT NULL
    ) STRICT;
"""


class MigrationRunner:
    """Apply ``.sql`` migrations to a SQLite connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection
        with serialization_lock(self._con):
            self._con.execute(_TRACK_TABLE_DDL)

    def applied(self) -> dict[str, str]:
        """Return ``{migration_id: applied_checksum}`` for already-applied rows."""

        with serialization_lock(self._con):
            rows = self._con.execute("SELECT id, checksum FROM _migration").fetchall()
        return {row["id"]: row["checksum"] for row in rows}

    def apply_directory(self, directory: Path) -> list[Migration]:
        """Apply every ``.sql`` file in ``directory``, lexical order."""

        return self.apply_migrations(discover_migrations(directory))

    def apply_migrations(self, migrations: list[Migration]) -> list[Migration]:
        applied = self.applied()
        newly_applied: list[Migration] = []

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
        """Run one migration body and its ledger row as one unit."""

        with atomic(self._con):
            for statement in split_statements(migration.sql):
                self._con.execute(statement)
            self._con.execute(
                "INSERT INTO _migration (id, applied_at, checksum) VALUES (?, ?, ?)",
                (
                    migration.id,
                    to_timestamp_text(datetime.now(UTC)),
                    migration.checksum,
                ),
            )


def split_statements(script: str) -> list[str]:
    """Split a migration body into individually executable statements.

    Accumulates lines until ``sqlite3.complete_statement`` agrees a statement
    has terminated, so a semicolon inside a string literal or a comment does
    not split one statement into two broken halves. A trailing fragment that
    never completes is returned as-is, letting SQLite raise the real syntax
    error against the actual text rather than being silently dropped.
    """

    statements: list[str] = []
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if buffer.strip() and sqlite3.complete_statement(buffer):
            statements.append(buffer)
            buffer = ""
    if buffer.strip():
        statements.append(buffer)
    return statements


__all__ = ["MigrationRunner", "split_statements"]
