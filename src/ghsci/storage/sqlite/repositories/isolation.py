"""SQLite adapter for the isolation records (21_MULTI_USER.md §7.2).

Follows ``repositories/project_config.py``: ``_serde`` for canonical
encodings, ``transaction.atomic`` for write scopes, row→DTO converters at the
bottom. Idempotent writes throughout — both the uploads cutover migration and
a transfer resume re-run over rows they may already have written.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from ghsci.storage.interfaces.isolation import (
    LegacyUploadMapping,
    TransferAsset,
    TransferOperation,
    TransferState,
)
from ghsci.storage.sqlite._serde import (
    from_timestamp_text,
    require_timestamp,
    to_timestamp_text,
)
from ghsci.storage.sqlite.transaction import atomic, execute, fetch_all, fetch_one

_MAPPING_COLUMNS = (
    "id, project_id, owner_id, canonical_path, resolved_path, content_sha256, "
    "created_at"
)
_OPERATION_COLUMNS = (
    "id, project_id, src_owner_id, dst_owner_id, state, idempotency_key, error, "
    "created_at, updated_at, completed_at"
)
_ASSET_COLUMNS = "operation_id, src_path, dst_path, content_sha256, copied_at"

#: States a transfer can still progress from.
_NON_TERMINAL = (
    "pending",
    "uploads_copied",
    "config_updated",
    "duck_updated",
    "mirrored",
    "verified",
)


class SqliteIsolationRepository:
    """``legacy_upload_mapping`` + the transfer ledger."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    # --- legacy upload catalog ---------------------------------------

    def record_legacy_mapping(self, mapping: LegacyUploadMapping) -> None:
        execute(
            self._con,
            f"INSERT INTO legacy_upload_mapping ({_MAPPING_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (project_id, canonical_path) DO UPDATE SET "
            "owner_id = excluded.owner_id, "
            "resolved_path = excluded.resolved_path, "
            "content_sha256 = excluded.content_sha256",
            (
                mapping.id,
                mapping.project_id,
                mapping.owner_id,
                mapping.canonical_path,
                mapping.resolved_path,
                mapping.content_sha256,
                to_timestamp_text(mapping.created_at),
            ),
        )

    def legacy_mappings_for_project(
        self, project_id: str, owner_id: str
    ) -> list[LegacyUploadMapping]:
        rows = fetch_all(
            self._con,
            f"SELECT {_MAPPING_COLUMNS} FROM legacy_upload_mapping "
            "WHERE project_id = ? AND owner_id = ? ORDER BY canonical_path",
            (project_id, owner_id),
        )
        return [_to_mapping(row) for row in rows]

    def delete_isolation_records_for_project(self, project_id: str) -> int:
        with atomic(self._con):
            removed = execute(
                self._con,
                "DELETE FROM legacy_upload_mapping WHERE project_id = ?",
                (project_id,),
            )
            # Assets cascade from their operation.
            removed += execute(
                self._con,
                "DELETE FROM ownership_transfer_operation WHERE project_id = ?",
                (project_id,),
            )
            return removed

    def reassign_legacy_mappings(
        self, project_id: str, *, dst_owner_id: str, resolved_paths: dict[str, str]
    ) -> None:
        with atomic(self._con):
            for canonical, resolved in resolved_paths.items():
                execute(
                    self._con,
                    "UPDATE legacy_upload_mapping SET owner_id = ?, resolved_path = ? "
                    "WHERE project_id = ? AND canonical_path = ?",
                    (dst_owner_id, resolved, project_id, canonical),
                )

    def purge_all_isolation_records(self) -> int:
        with atomic(self._con):
            removed = execute(self._con, "DELETE FROM legacy_upload_mapping")
            # Assets cascade from the operations.
            removed += execute(self._con, "DELETE FROM ownership_transfer_operation")
            return removed

    # --- transfer ledger ----------------------------------------------

    def start_transfer(self, operation: TransferOperation) -> TransferOperation:
        with atomic(self._con):
            existing = fetch_one(
                self._con,
                f"SELECT {_OPERATION_COLUMNS} FROM ownership_transfer_operation "
                "WHERE idempotency_key = ?",
                (operation.idempotency_key,),
            )
            if existing is not None:
                # Retrying the same logical transfer resumes it rather than
                # starting a second one (§6.5).
                return _to_operation(existing)
            execute(
                self._con,
                f"INSERT INTO ownership_transfer_operation ({_OPERATION_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    operation.id,
                    operation.project_id,
                    operation.src_owner_id,
                    operation.dst_owner_id,
                    operation.state,
                    operation.idempotency_key,
                    operation.error,
                    to_timestamp_text(operation.created_at),
                    to_timestamp_text(operation.updated_at),
                    to_timestamp_text(operation.completed_at),
                ),
            )
            return operation

    def get_transfer(self, operation_id: str) -> TransferOperation | None:
        row = fetch_one(
            self._con,
            f"SELECT {_OPERATION_COLUMNS} FROM ownership_transfer_operation "
            "WHERE id = ?",
            (operation_id,),
        )
        return None if row is None else _to_operation(row)

    def active_transfer_for_project(self, project_id: str) -> TransferOperation | None:
        placeholders = ",".join(["?"] * len(_NON_TERMINAL))
        row = fetch_one(
            self._con,
            f"SELECT {_OPERATION_COLUMNS} FROM ownership_transfer_operation "
            f"WHERE project_id = ? AND state IN ({placeholders}) "
            "ORDER BY created_at DESC",
            (project_id, *_NON_TERMINAL),
        )
        return None if row is None else _to_operation(row)

    def active_transfer_for_owner(self, owner_id: str) -> TransferOperation | None:
        placeholders = ",".join(["?"] * len(_NON_TERMINAL))
        row = fetch_one(
            self._con,
            f"SELECT {_OPERATION_COLUMNS} FROM ownership_transfer_operation "
            f"WHERE (src_owner_id = ? OR dst_owner_id = ?) "
            f"AND state IN ({placeholders}) "
            "ORDER BY created_at DESC",
            (owner_id, owner_id, *_NON_TERMINAL),
        )
        return None if row is None else _to_operation(row)

    def advance_transfer(
        self, operation_id: str, state: TransferState, *, at: datetime
    ) -> None:
        completed = to_timestamp_text(at) if state == "done" else None
        execute(
            self._con,
            "UPDATE ownership_transfer_operation SET state = ?, updated_at = ?, "
            "completed_at = COALESCE(?, completed_at) WHERE id = ?",
            (state, to_timestamp_text(at), completed, operation_id),
        )

    def fail_transfer(self, operation_id: str, error: str, *, at: datetime) -> None:
        execute(
            self._con,
            "UPDATE ownership_transfer_operation SET state = 'failed', error = ?, "
            "updated_at = ? WHERE id = ?",
            (error, to_timestamp_text(at), operation_id),
        )

    def record_asset(self, asset: TransferAsset) -> None:
        execute(
            self._con,
            f"INSERT INTO ownership_transfer_asset ({_ASSET_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (operation_id, src_path) DO UPDATE SET "
            "dst_path = excluded.dst_path, "
            "content_sha256 = excluded.content_sha256, "
            "copied_at = excluded.copied_at",
            (
                asset.operation_id,
                asset.src_path,
                asset.dst_path,
                asset.content_sha256,
                to_timestamp_text(asset.copied_at),
            ),
        )

    def assets_for_transfer(self, operation_id: str) -> list[TransferAsset]:
        rows = fetch_all(
            self._con,
            f"SELECT {_ASSET_COLUMNS} FROM ownership_transfer_asset "
            "WHERE operation_id = ? ORDER BY src_path",
            (operation_id,),
        )
        return [_to_asset(row) for row in rows]


# --- Row → DTO converters --------------------------------------------


def _to_mapping(row: sqlite3.Row) -> LegacyUploadMapping:
    return LegacyUploadMapping(
        id=row["id"],
        project_id=row["project_id"],
        owner_id=row["owner_id"],
        canonical_path=row["canonical_path"],
        resolved_path=row["resolved_path"],
        content_sha256=row["content_sha256"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
    )


def _to_operation(row: sqlite3.Row) -> TransferOperation:
    return TransferOperation(
        id=row["id"],
        project_id=row["project_id"],
        src_owner_id=row["src_owner_id"],
        dst_owner_id=row["dst_owner_id"],
        state=row["state"],
        idempotency_key=row["idempotency_key"],
        error=row["error"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
        updated_at=require_timestamp(row["updated_at"], column="updated_at"),
        completed_at=from_timestamp_text(row["completed_at"]),
    )


def _to_asset(row: sqlite3.Row) -> TransferAsset:
    return TransferAsset(
        operation_id=row["operation_id"],
        src_path=row["src_path"],
        dst_path=row["dst_path"],
        content_sha256=row["content_sha256"],
        copied_at=from_timestamp_text(row["copied_at"]),
    )
