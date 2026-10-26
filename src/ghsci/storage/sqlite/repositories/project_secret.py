"""SQLite-backed ``ProjectSecretRepository`` over the control plane.

Ciphertexts only; the house pattern otherwise (`_serde` encodings,
``transaction`` helpers, row→DTO at the bottom).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from uuid import UUID

from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_secret import ProjectSecret
from ghsci.storage.sqlite._serde import (
    placeholders,
    require_timestamp,
    to_timestamp_text,
    to_uuid_text,
)
from ghsci.storage.sqlite.transaction import atomic, execute, fetch_all, fetch_one

_COLUMNS = "project_id, name, key_version, ciphertext, updated_at"


class SqliteProjectSecretRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    def get(self, project_id: ProjectId, name: str) -> ProjectSecret | None:
        row = fetch_one(
            self._con,
            f"SELECT {_COLUMNS} FROM project_secret WHERE project_id = ? AND name = ?",  # noqa: S608 - constant columns
            (to_uuid_text(project_id), name),
        )
        return None if row is None else _to_secret(row)

    def put(self, secret: ProjectSecret) -> None:
        with atomic(self._con):
            execute(
                self._con,
                f"INSERT INTO project_secret ({_COLUMNS}) VALUES (?, ?, ?, ?, ?) "  # noqa: S608 - constant columns
                "ON CONFLICT (project_id, name) DO UPDATE SET "
                "key_version = excluded.key_version, "
                "ciphertext = excluded.ciphertext, "
                "updated_at = excluded.updated_at",
                (
                    to_uuid_text(secret.project_id),
                    secret.name,
                    secret.key_version,
                    secret.ciphertext,
                    to_timestamp_text(secret.updated_at),
                ),
            )

    def names(self, project_id: ProjectId) -> list[str]:
        rows = fetch_all(
            self._con,
            "SELECT name FROM project_secret WHERE project_id = ? ORDER BY name",
            (to_uuid_text(project_id),),
        )
        return [row["name"] for row in rows]

    def delete(self, project_id: ProjectId, names: Iterable[str]) -> int:
        doomed = list(names)
        if not doomed:
            return 0
        with atomic(self._con):
            return execute(
                self._con,
                "DELETE FROM project_secret WHERE project_id = ? "  # noqa: S608 - bound placeholders
                f"AND name IN ({placeholders(len(doomed))})",
                (to_uuid_text(project_id), *doomed),
            )

    def delete_for_project(self, project_id: ProjectId) -> int:
        with atomic(self._con):
            return execute(
                self._con,
                "DELETE FROM project_secret WHERE project_id = ?",
                (to_uuid_text(project_id),),
            )

    def list_all(self) -> list[ProjectSecret]:
        rows = fetch_all(
            self._con,
            f"SELECT {_COLUMNS} FROM project_secret ORDER BY project_id, name",  # noqa: S608 - constant columns
        )
        return [_to_secret(row) for row in rows]


def _to_secret(row: sqlite3.Row) -> ProjectSecret:
    return ProjectSecret(
        project_id=ProjectId(UUID(row["project_id"])),
        name=row["name"],
        key_version=row["key_version"],
        ciphertext=bytes(row["ciphertext"]),
        updated_at=require_timestamp(row["updated_at"], column="updated_at"),
    )
