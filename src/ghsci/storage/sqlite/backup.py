"""SQLite online-backup + verification primitives.

Lives here because ADR 0003 confines ``import sqlite3`` to this package: the
operator commands in ``ghsci.auth`` need a *consistent copy of a live
database*, and that is a SQLite capability, not a domain concern. Two
functions, no policy — rotation, naming, fsync ordering and what gets backed
up all belong to the caller.

``Connection.backup`` rather than ``shutil.copy``: it copies page-by-page under
the same locking the writer uses, so a snapshot taken while the API is serving
is a real point-in-time database instead of a torn one that only fails when
somebody tries to restore it.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path


class BackupVerificationError(RuntimeError):
    """A copy failed ``PRAGMA integrity_check``; it is not a usable backup."""


def online_backup(source: Path, destination: Path) -> None:
    """Copy ``source`` to ``destination`` consistently, live writer or not.

    The destination is checkpointed with ``wal_checkpoint(TRUNCATE)`` so the
    archived file is self-contained: a backup that still needs its ``-wal``
    sidecar is one that arrives at the restore missing half its recent writes.
    """

    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(destination))
        try:
            src.backup(dst)
            dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            dst.close()
    finally:
        src.close()


def verify(path: Path) -> None:
    """Raise unless ``path`` is a structurally sound SQLite database.

    Run against the *copy*, before it is given the name anything looks for — a
    truncated file passes every existence check and fails only at the restore,
    which is the one moment nobody can afford it.
    """

    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise BackupVerificationError(f"{path}: {exc}") from exc
    try:
        result = con.execute("PRAGMA integrity_check").fetchone()
    except sqlite3.Error as exc:
        raise BackupVerificationError(f"{path}: {exc}") from exc
    finally:
        con.close()
    if not result or result[0] != "ok":
        raise BackupVerificationError(f"{path}: integrity_check returned {result!r}")


__all__ = ["BackupVerificationError", "online_backup", "verify"]
