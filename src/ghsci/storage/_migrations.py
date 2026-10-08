"""Backend-neutral migration discovery and drift detection.

Extracted from ``storage/duckdb/migrations.py`` when the SQLite control plane
landed (ADR 0003). The *runner* is per-backend — it owns the connection type
and the transaction helper — but the file discovery, the checksum, and above all
the drift exception are shared: ``MigrationChecksumMismatch`` is caught by class
identity in ``storage/duckdb/backend.py`` and in the contract tier, so two
backends must raise the *same* type rather than two lookalikes.

The clean-start baseline states final schema directly. Once applied, posture is
forward-only: files are tracked in ``_migration``, reopening is a no-op, and a
checksum change is drift rather than a migration. Recovery is a new numbered
file, never a checksum exception.

**The identity series is the exception, and by construction.** ``auth.sqlite``
survives every data reset (``v1/auth/0001_identity.sql``), so its migrations are
applied on running deployments from the first release onward — it has no
pre-release window in which to restate a final shape. It therefore migrates
forward with additive ``ALTER TABLE … ADD COLUMN``; that one form is carved out
of the structural check in ``tests/unit/storage/test_migration_runner.py``, and
nothing else is.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path


class MigrationError(Exception):
    """Base for migration-runner failures."""


class MigrationChecksumMismatch(MigrationError):
    """A migration file's checksum changed since it was applied.

    Two different situations, and the message says both, because only the
    reader knows which one this is:

    * **The migration is in production.** Author a new numbered migration that
      performs the additive change you intended. Never edit the applied file.
    * **You edited a baseline before release**, which is how schema changes are
      made in this project for the DISPOSABLE series (§ final-state baselines).
      The local database is simply behind. ``make rebaseline
      REBASELINE_ARGS=--apply`` reconciles it — verifying the schema against
      what the files now produce, and refusing outright if a table it would
      rebuild holds rows.

    Not for ``auth.sqlite``: the identity series is applied on running
    deployments and is never edited, so a checksum drift there is always the
    first case. Reconciling it is not an option — rebaseline would have to
    rebuild tables holding real identity rows, which it refuses.

    The message names the APPLYING form deliberately. Bare ``make rebaseline``
    reports and writes nothing, so an operator who follows the advice literally
    sees the drift described back to them and the process still refuses to
    start — which reads as the recovery being broken rather than not yet run.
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
            f"applied={applied_checksum} file={file_checksum}. "
            "An applied migration is history: author the NEXT numbered one "
            "instead of editing this file. Every series is forward-only — "
            "`tests/unit/storage/test_migration_checksums.py` catches the edit "
            "in CI, and reaching this message means a database somewhere "
            "already applied the old bytes. "
            "If this is a local database you can afford to lose and the "
            "migration has NOT shipped, `make rebaseline REBASELINE_ARGS=--apply` "
            "reconciles it (SQLite only; it refuses to rebuild any table that "
            "holds rows — drop the argument to see the report first)."
        )
        self.migration_id = migration_id
        self.applied_checksum = applied_checksum
        self.file_checksum = file_checksum


_MIGRATION_NAME = re.compile(r"^[0-9]{4}_[a-z0-9_]+\.sql$")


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

    if not directory.is_dir():
        raise MigrationError(f"migration directory not found: {directory}")
    items: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        if _MIGRATION_NAME.fullmatch(path.name) is None:
            raise MigrationError(
                f"invalid migration filename {path.name!r}; expected "
                "NNNN_lower_snake_case.sql"
            )
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            raise MigrationError(f"migration is empty: {path}")
        items.append(
            Migration(id=path.name, path=path, sql=text, checksum=checksum(text))
        )
    if not items:
        raise MigrationError(f"migration directory contains no SQL files: {directory}")
    return items


def pending_migrations(
    migrations: list[Migration], applied: dict[str, str]
) -> list[Migration]:
    """The migrations not yet in ``applied`` (``{id: checksum}``), in order.

    Every already-applied checksum is validated before anything is returned, so
    an early new migration cannot commit before drift in a later file is
    discovered. Raises ``MigrationChecksumMismatch``.
    """

    for migration in migrations:
        if migration.id in applied and applied[migration.id] != migration.checksum:
            raise MigrationChecksumMismatch(
                migration_id=migration.id,
                applied_checksum=applied[migration.id],
                file_checksum=migration.checksum,
            )
    return [migration for migration in migrations if migration.id not in applied]


__all__ = [
    "Migration",
    "MigrationChecksumMismatch",
    "MigrationError",
    "checksum",
    "discover_migrations",
    "pending_migrations",
]
