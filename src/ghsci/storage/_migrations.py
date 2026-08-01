"""Backend-neutral migration discovery and drift detection.

Extracted from ``storage/duckdb/migrations.py`` when the SQLite control plane
landed (ADR 0003). The *runner* is per-backend — it owns the connection type
and the transaction helper — but the file discovery, the checksum, and above all
the drift exception are shared: ``MigrationChecksumMismatch`` is caught by class
identity in ``storage/duckdb/backend.py`` and in the contract tier, so two
backends must raise the *same* type rather than two lookalikes.

Posture is unchanged (``docs/architecture/02_DATABASE_ARCHITECTURE.md``): forward
only, additive within a major version, tracked per database in ``_migration``,
idempotent on re-run, and a checksum change on an already-applied file is drift
rather than a new migration. Recovery is always a new file with a higher number.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path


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


@dataclass(frozen=True)
class Migration:
    """One ``.sql`` file resolved from disk."""

    id: str  # filename (e.g. ``0001_control_plane.sql``)
    path: Path
    sql: str
    checksum: str  # sha256 of the raw bytes


def checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def discover_migrations(directory: Path) -> list[Migration]:
    """Return ``.sql`` files in lexical order, hashed for drift detection."""

    if not directory.exists():
        return []
    items: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        text = path.read_text(encoding="utf-8")
        items.append(
            Migration(id=path.name, path=path, sql=text, checksum=checksum(text))
        )
    return items


__all__ = [
    "Migration",
    "MigrationChecksumMismatch",
    "MigrationError",
    "checksum",
    "discover_migrations",
]
