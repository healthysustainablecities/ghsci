"""SQLite-backed ``IncidentRepository``.

Append-only. The DuckDB adapter needed an explicit ``?::UUID`` cast inside its
keyset row-value comparison because DuckDB refuses VARCHAR→UUID coercion in a
STRUCT comparison; here every id is already canonical TEXT, so the row-value
comparison — supported by SQLite since 3.15 — needs no cast and matches the
``ORDER BY`` exactly.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any

from ghsci.storage.errors import NotFoundError
from ghsci.storage.interfaces.incident import IncidentRecord, IncidentWrite
from ghsci.storage.sqlite._serde import (
    from_json_text,
    require_bool,
    require_timestamp,
    to_bool_int,
    to_json_text,
    to_timestamp_text,
    to_uuid_text,
)
from ghsci.storage.sqlite.transaction import atomic, fetch_all, fetch_one

_COLUMNS = (
    "id, project_id, run_id, task_id, occurred_at, severity, error_code, "
    "error_subtype, component, operation, user_message, technical_summary, "
    "retryable, database_invalidated, code_version, runtime_versions_json, "
    "diagnostic_context_json, log_artifact_uri, created_at"
)

# Three keys, because two are not total: timestamps collide, and a page
# boundary that cannot order its rows deterministically duplicates or skips one.
_ORDER_NEWEST = "occurred_at DESC, created_at DESC, id DESC"
_ORDER_OLDEST = "occurred_at ASC, created_at ASC, id ASC"


class SqliteIncidentRepository:
    """``incidents`` adapter against SQLite."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    def record(self, incident: IncidentWrite) -> IncidentRecord:
        """Persist one incident, idempotently on its ``id``.

        The id is minted by whoever caught the failure — including inside the
        apply worker — so a replayed IPC event writes no second row.
        """

        now = datetime.now(UTC)
        with atomic(self._con):
            self._con.execute(
                f"INSERT INTO incidents ({_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO NOTHING",
                (
                    incident.id,
                    to_uuid_text(incident.project_id),
                    to_uuid_text(incident.run_id),
                    to_uuid_text(incident.task_id),
                    to_timestamp_text(incident.occurred_at),
                    incident.severity,
                    incident.error_code,
                    incident.error_subtype,
                    incident.component,
                    incident.operation,
                    incident.user_message,
                    incident.technical_summary,
                    to_bool_int(incident.retryable),
                    to_bool_int(incident.database_invalidated),
                    incident.code_version,
                    to_json_text(incident.runtime_versions),
                    to_json_text(incident.diagnostic_context),
                    incident.log_artifact_uri,
                    to_timestamp_text(now),
                ),
            )
            # Read back rather than returning the constructed row: on a
            # conflicting id the stored row is the winner, and returning the
            # rejected write would report a persistence that did not happen.
            return self.get(incident.id)

    def get(self, incident_id: str) -> IncidentRecord:
        row = fetch_one(
            self._con,
            f"SELECT {_COLUMNS} FROM incidents WHERE id = ?",
            (incident_id,),
        )
        if row is None:
            raise NotFoundError(f"incident {incident_id} not found")
        return _to_record(row)

    def list_for_run(self, run_id: str) -> list[IncidentRecord]:
        rows = fetch_all(
            self._con,
            f"SELECT {_COLUMNS} FROM incidents WHERE run_id = ? "
            f"ORDER BY {_ORDER_NEWEST}",
            (to_uuid_text(run_id),),
        )
        return [_to_record(r) for r in rows]

    def list_for_project(
        self,
        project_id: str,
        *,
        limit: int = 50,
        before: tuple[Any, ...] | None = None,
    ) -> list[IncidentRecord]:
        """Newest first, keyset-paged on ``(occurred_at, created_at, id)``."""

        params: list[Any] = [to_uuid_text(project_id)]
        cursor_clause = ""
        if before is not None:
            occurred_at, created_at, incident_id = before
            cursor_clause = " AND (occurred_at, created_at, id) < (?, ?, ?)"
            params += [
                to_timestamp_text(occurred_at)
                if isinstance(occurred_at, datetime)
                else occurred_at,
                to_timestamp_text(created_at)
                if isinstance(created_at, datetime)
                else created_at,
                str(incident_id),
            ]
        params.append(limit)
        rows = fetch_all(
            self._con,
            f"SELECT {_COLUMNS} FROM incidents WHERE project_id = ?"
            f"{cursor_clause} ORDER BY {_ORDER_NEWEST} LIMIT ?",
            tuple(params),
        )
        return [_to_record(r) for r in rows]

    def root_for_run(self, run_id: str) -> IncidentRecord | None:
        """The incident that best explains why a run failed.

        Three tiers, because a failed run does not always contain a fatal:
        preparation failures, project-open errors and worker crashes can produce
        a run whose incidents are all ``error``.
        """

        for where in ("severity = 'fatal'", "task_id IS NULL", "1 = 1"):
            row = fetch_one(
                self._con,
                f"SELECT {_COLUMNS} FROM incidents WHERE run_id = ? AND {where} "
                f"ORDER BY {_ORDER_OLDEST} LIMIT 1",
                (to_uuid_text(run_id),),
            )
            if row is not None:
                return _to_record(row)
        return None

    def delete_for_project(self, project_id: str) -> int:
        with atomic(self._con):
            cur = self._con.execute(
                "DELETE FROM incidents WHERE project_id = ?",
                (to_uuid_text(project_id),),
            )
            return int(cur.rowcount)


def _to_record(row: Any) -> IncidentRecord:
    return IncidentRecord(
        id=row["id"],
        project_id=row["project_id"],
        run_id=row["run_id"],
        task_id=row["task_id"],
        occurred_at=require_timestamp(row["occurred_at"], column="occurred_at"),
        severity=row["severity"],
        error_code=row["error_code"],
        error_subtype=row["error_subtype"],
        component=row["component"],
        operation=row["operation"],
        user_message=row["user_message"],
        technical_summary=row["technical_summary"],
        retryable=require_bool(row["retryable"], column="retryable"),
        database_invalidated=require_bool(
            row["database_invalidated"], column="database_invalidated"
        ),
        code_version=row["code_version"],
        runtime_versions=from_json_text(row["runtime_versions_json"]) or {},
        diagnostic_context=from_json_text(row["diagnostic_context_json"]) or {},
        log_artifact_uri=row["log_artifact_uri"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
    )


__all__ = ["SqliteIncidentRepository"]
