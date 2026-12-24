"""SQLite adapter for the project-deletion ledger (21_MULTI_USER.md §7.2).

Follows ``repositories/isolation.py``: ``_serde`` for canonical encodings,
``transaction.atomic`` for write scopes, row→DTO converters at the bottom.

The claim is the same compare-and-set the workflow engine uses for
``workflow_runs.advance_token`` (``repositories/workflow.py:259``), for the same
reason: the row count of a conditional UPDATE decides the winner, so two
runners cannot both believe they own one operation.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from ghsci.storage.interfaces.deletion import (
    ACTIVE_DELETION_STAGES,
    DeletionStage,
    ErrorCategory,
    ProjectDeletionOperation,
)
from ghsci.storage.sqlite._serde import (
    from_timestamp_text,
    require_timestamp,
    to_timestamp_text,
)
from ghsci.storage.sqlite.transaction import atomic, execute, fetch_one

_COLUMNS = (
    "id, project_id, idempotency_key, requested_by, stage, attempts, "
    "next_attempt_at, error_category, error_message, claim_token, boot_id, "
    "claimed_at, created_at, updated_at, completed_at"
)

_ACTIVE = ",".join(["?"] * len(ACTIVE_DELETION_STAGES))


class SqliteProjectDeletionRepository:
    """The durable ledger a deletion resumes from."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    # --- operation lifecycle ------------------------------------------

    def start_deletion(
        self, operation: ProjectDeletionOperation
    ) -> ProjectDeletionOperation:
        with atomic(self._con):
            existing = fetch_one(
                self._con,
                f"SELECT {_COLUMNS} FROM project_deletion_operation "
                "WHERE idempotency_key = ?",
                (operation.idempotency_key,),
            )
            if existing is not None:
                found = _to_operation(existing)
                # A finished deletion answers a repeated request, unless the id
                # holds a project again: that one is a new deletion.
                if found.stage != "done" or not fetch_one(
                    self._con,
                    "SELECT 1 FROM projects WHERE id = ?",
                    (operation.project_id,),
                ):
                    return found
                execute(
                    self._con,
                    "DELETE FROM project_deletion_operation WHERE id = ?",
                    (found.id,),
                )
            execute(
                self._con,
                f"INSERT INTO project_deletion_operation ({_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    operation.id,
                    operation.project_id,
                    operation.idempotency_key,
                    operation.requested_by,
                    operation.stage,
                    operation.attempts,
                    to_timestamp_text(operation.next_attempt_at),
                    operation.error_category,
                    operation.error_message,
                    operation.claim_token,
                    operation.boot_id,
                    to_timestamp_text(operation.claimed_at),
                    to_timestamp_text(operation.created_at),
                    to_timestamp_text(operation.updated_at),
                    to_timestamp_text(operation.completed_at),
                ),
            )
            return operation

    def get_deletion(self, operation_id: str) -> ProjectDeletionOperation | None:
        row = fetch_one(
            self._con,
            f"SELECT {_COLUMNS} FROM project_deletion_operation WHERE id = ?",
            (operation_id,),
        )
        return None if row is None else _to_operation(row)

    def reopen_deletion(self, operation_id: str, *, at: datetime) -> bool:
        """Back to the stage before the one that failed, so the reconciler
        retries it. `failed` is the only stage that moves — an operation that
        merely backed off is already eligible, and `done` has nothing left."""

        return (
            execute(
                self._con,
                "UPDATE project_deletion_operation SET stage = CASE "
                "WHEN stage = 'failed' THEN 'pending' ELSE stage END, "
                "attempts = 0, next_attempt_at = NULL, error_category = NULL, "
                "error_message = NULL, claim_token = NULL, boot_id = NULL, "
                "claimed_at = NULL, updated_at = ? "
                "WHERE id = ? AND stage <> 'done'",
                (to_timestamp_text(at), operation_id),
            )
            == 1
        )

    def active_deletion_for_project(
        self, project_id: str
    ) -> ProjectDeletionOperation | None:
        row = fetch_one(
            self._con,
            f"SELECT {_COLUMNS} FROM project_deletion_operation "
            f"WHERE project_id = ? AND stage IN ({_ACTIVE}) "
            "ORDER BY created_at DESC",
            (project_id, *ACTIVE_DELETION_STAGES),
        )
        return None if row is None else _to_operation(row)

    # --- advancement claim ---------------------------------------------

    def claim_next(
        self, *, token: str, boot_id: str, now: datetime
    ) -> ProjectDeletionOperation | None:
        """SELECT then conditional UPDATE, in one ``BEGIN IMMEDIATE`` scope.

        The write lock is taken up front (``transaction.atomic``), so the row
        read here cannot be claimed by another connection before the UPDATE.
        The ``claim_token IS NULL`` predicate stays regardless: it is what makes
        the claim correct rather than merely likely.
        """

        stamp = to_timestamp_text(now)
        with atomic(self._con):
            row = fetch_one(
                self._con,
                f"SELECT {_COLUMNS} FROM project_deletion_operation "
                f"WHERE stage IN ({_ACTIVE}) AND claim_token IS NULL "
                "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
                "ORDER BY created_at",
                (*ACTIVE_DELETION_STAGES, stamp),
            )
            if row is None:
                return None
            claimed = execute(
                self._con,
                "UPDATE project_deletion_operation SET claim_token = ?, "
                "boot_id = ?, claimed_at = ? WHERE id = ? AND claim_token IS NULL",
                (token, boot_id, stamp, row["id"]),
            )
            if claimed != 1:
                return None
            return _to_operation(row).model_copy(
                update={"claim_token": token, "boot_id": boot_id, "claimed_at": now}
            )

    def claim(
        self, operation_id: str, *, token: str, boot_id: str, now: datetime
    ) -> bool:
        return (
            execute(
                self._con,
                "UPDATE project_deletion_operation SET claim_token = ?, boot_id = ?, "
                f"claimed_at = ? WHERE id = ? AND stage IN ({_ACTIVE}) "
                "AND claim_token IS NULL",
                (
                    token,
                    boot_id,
                    to_timestamp_text(now),
                    operation_id,
                    *ACTIVE_DELETION_STAGES,
                ),
            )
            == 1
        )

    def release(self, operation_id: str, *, token: str) -> bool:
        return (
            execute(
                self._con,
                "UPDATE project_deletion_operation SET claim_token = NULL, "
                "boot_id = NULL, claimed_at = NULL WHERE id = ? AND claim_token = ?",
                (operation_id, token),
            )
            == 1
        )

    def clear_stale_claims(self, *, current_boot_id: str) -> int:
        """The NULL arm is not redundant — in SQL ``NULL <> 'boot'`` is NULL,
        not true, so a claim with no boot id would match nothing here and wedge
        its operation permanently. Same reasoning as
        ``clear_stale_advance_claims``."""

        return execute(
            self._con,
            "UPDATE project_deletion_operation SET claim_token = NULL, "
            "boot_id = NULL, claimed_at = NULL WHERE claim_token IS NOT NULL "
            "AND (boot_id IS NULL OR boot_id <> ?)",
            (current_boot_id,),
        )

    # --- progress -------------------------------------------------------

    def advance(
        self,
        operation_id: str,
        stage: DeletionStage,
        *,
        token: str,
        at: datetime,
    ) -> bool:
        """Guarded by the claim token: a runner whose claim was cleared out from
        under it (a stale-claim sweep, an operator resume) must not still be able
        to write a stage transition."""

        stamp = to_timestamp_text(at)
        return (
            execute(
                self._con,
                "UPDATE project_deletion_operation SET stage = ?, attempts = 0, "
                "next_attempt_at = NULL, error_category = NULL, error_message = NULL, "
                "updated_at = ?, completed_at = CASE WHEN ? = 'done' THEN ? "
                "ELSE completed_at END WHERE id = ? AND claim_token = ?",
                (stage, stamp, stage, stamp, operation_id, token),
            )
            == 1
        )

    def record_failure(
        self,
        operation_id: str,
        *,
        category: ErrorCategory,
        message: str,
        next_attempt_at: datetime | None,
        at: datetime,
    ) -> None:
        with atomic(self._con):
            execute(
                self._con,
                "UPDATE project_deletion_operation SET attempts = attempts + 1, "
                "error_category = ?, error_message = ?, next_attempt_at = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    category,
                    message,
                    to_timestamp_text(next_attempt_at),
                    to_timestamp_text(at),
                    operation_id,
                ),
            )
            if category == "terminal":
                # Stop retrying, and stop claiming: `failed` is outside
                # ACTIVE_DELETION_STAGES, so the reconciler will not pick it up
                # again until an operator resumes it explicitly.
                execute(
                    self._con,
                    "UPDATE project_deletion_operation SET stage = 'failed' "
                    "WHERE id = ?",
                    (operation_id,),
                )

    def park(
        self,
        operation_id: str,
        *,
        message: str,
        next_attempt_at: datetime,
        at: datetime,
    ) -> None:
        """Waiting on someone else's work — a running workflow owns the project.

        Deliberately does NOT bump ``attempts``: a long apply would otherwise
        walk a perfectly healthy operation into the terminal cap, and "the user
        kept the project busy" is not a deletion failure.
        """

        execute(
            self._con,
            "UPDATE project_deletion_operation SET error_category = 'blocked', "
            "error_message = ?, next_attempt_at = ?, updated_at = ? WHERE id = ?",
            (
                message,
                to_timestamp_text(next_attempt_at),
                to_timestamp_text(at),
                operation_id,
            ),
        )

    def record_stage(
        self,
        operation_id: str,
        stage: DeletionStage,
        *,
        at: datetime,
        completed: bool,
        remainder: str | None = None,
        error_message: str | None = None,
    ) -> None:
        stamp = to_timestamp_text(at)
        execute(
            self._con,
            "INSERT INTO project_deletion_stage "
            "(operation_id, stage, attempts, remainder, error_message, "
            "started_at, completed_at) VALUES (?, ?, 1, ?, ?, ?, ?) "
            "ON CONFLICT (operation_id, stage) DO UPDATE SET "
            "attempts = project_deletion_stage.attempts + 1, "
            "remainder = excluded.remainder, "
            "error_message = excluded.error_message, "
            "completed_at = excluded.completed_at",
            (
                operation_id,
                stage,
                remainder,
                error_message,
                stamp,
                stamp if completed else None,
            ),
        )


# --- Row → DTO converters --------------------------------------------


def _to_operation(row: sqlite3.Row) -> ProjectDeletionOperation:
    return ProjectDeletionOperation(
        id=row["id"],
        project_id=row["project_id"],
        idempotency_key=row["idempotency_key"],
        requested_by=row["requested_by"],
        stage=row["stage"],
        attempts=row["attempts"],
        next_attempt_at=from_timestamp_text(row["next_attempt_at"]),
        error_category=row["error_category"],
        error_message=row["error_message"],
        claim_token=row["claim_token"],
        boot_id=row["boot_id"],
        claimed_at=from_timestamp_text(row["claimed_at"]),
        created_at=require_timestamp(row["created_at"], column="created_at"),
        updated_at=require_timestamp(row["updated_at"], column="updated_at"),
        completed_at=from_timestamp_text(row["completed_at"]),
    )
