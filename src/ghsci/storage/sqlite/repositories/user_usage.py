"""SQLite-backed ``UserStorageUsageRepository`` over the control plane.

Follows the house pattern: `_serde` for canonical encodings, ``transaction``
helpers for scopes, row→DTO conversion at the bottom.
"""

from __future__ import annotations

import sqlite3

from ghsci.storage.interfaces.user_usage import UserStorageUsage
from ghsci.storage.sqlite._serde import require_timestamp, to_timestamp_text
from ghsci.storage.sqlite.transaction import atomic, execute, fetch_all

_COLUMNS = (
    "user_id, total_bytes, uploads_bytes, project_data_bytes, "
    "artifacts_bytes, measured_at"
)


class SqliteUserStorageUsageRepository:
    """The storage-cache adapter. One instance per control-plane connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    def list_all(self) -> dict[str, UserStorageUsage]:
        rows = fetch_all(self._con, f"SELECT {_COLUMNS} FROM user_storage_usage")
        return {row["user_id"]: _to_usage(row) for row in rows}

    def replace_all(self, rows: list[UserStorageUsage]) -> None:
        """DELETE + INSERT in one transaction.

        Not an upsert: the sweep measures every account, so rows it did not
        produce belong to accounts that no longer exist. Dropping them here is
        what keeps this cache invisible to the rest of the system — account
        deletion needs no hook into it.
        """

        with atomic(self._con):
            execute(self._con, "DELETE FROM user_storage_usage")
            for row in rows:
                execute(
                    self._con,
                    f"INSERT INTO user_storage_usage ({_COLUMNS}) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        row.user_id,
                        row.total_bytes,
                        row.uploads_bytes,
                        row.project_data_bytes,
                        row.artifacts_bytes,
                        to_timestamp_text(row.measured_at),
                    ),
                )

    def purge_all(self) -> None:
        with atomic(self._con):
            execute(self._con, "DELETE FROM user_storage_usage")


def _to_usage(row: sqlite3.Row) -> UserStorageUsage:
    return UserStorageUsage(
        user_id=row["user_id"],
        total_bytes=row["total_bytes"],
        uploads_bytes=row["uploads_bytes"],
        project_data_bytes=row["project_data_bytes"],
        artifacts_bytes=row["artifacts_bytes"],
        measured_at=require_timestamp(row["measured_at"], column="measured_at"),
    )
