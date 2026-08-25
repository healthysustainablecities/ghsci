"""Postgres ``IncidentRepository`` — global ``incidents`` table.

Append-only: rows are inserted once and never updated.

Almost everything the baseline does to timestamps is absent here, and that is the
point of the port rather than an omission. DuckDB's `TIMESTAMP` is naive and
converts an aware value to the writing host's LOCAL wall clock, so the baseline
carries a `_naive_utc` helper applied on insert AND to every pagination cursor —
without it an incident written at 12:00Z came back as 14:00 on a UTC+2 host, and
a cursor read back from a previous page landed two hours in the future and
repeated it. `TIMESTAMPTZ` stores the instant, so there is nothing to normalise.
"""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from ghsci.storage.errors import NotFoundError
from ghsci.storage.interfaces.incident import IncidentRecord, IncidentWrite
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_COLUMNS = (
    "id, project_id, run_id, task_id, occurred_at, severity, error_code, "
    "error_subtype, component, operation, user_message, technical_summary, "
    "retryable, database_invalidated, code_version, runtime_versions_json, "
    "diagnostic_context_json, log_artifact_uri, created_at"
)

# Newest first for listing; oldest first for root derivation. `id` is the final
# key in both so the order is TOTAL — timestamps collide, and a keyset page
# boundary that cannot break a tie will duplicate or skip a row.
_ORDER_NEWEST = "occurred_at DESC, created_at DESC, id DESC"
_ORDER_OLDEST = "occurred_at ASC, created_at ASC, id ASC"


def _row(d: dict[str, Any]) -> IncidentRecord:
    return IncidentRecord(
        id=str(d["id"]),
        project_id=str(d["project_id"]),
        run_id=str(d["run_id"]) if d["run_id"] is not None else None,
        task_id=str(d["task_id"]) if d["task_id"] is not None else None,
        occurred_at=d["occurred_at"],
        severity=d["severity"],
        error_code=d["error_code"],
        error_subtype=d["error_subtype"],
        component=d["component"],
        operation=d["operation"],
        user_message=d["user_message"],
        technical_summary=d["technical_summary"],
        retryable=bool(d["retryable"]),
        database_invalidated=bool(d["database_invalidated"]),
        code_version=d["code_version"],
        runtime_versions=json_or(d["runtime_versions_json"], {}),
        diagnostic_context=json_or(d["diagnostic_context_json"], {}),
        log_artifact_uri=d["log_artifact_uri"],
        created_at=d["created_at"],
    )


class PostgresIncidentRepository:
    def __init__(self, connections: PostgresConnections) -> None:
        self._connections = connections

    def record(self, incident: IncidentWrite) -> IncidentRecord:
        # ON CONFLICT DO NOTHING, then RETURNING will be empty on the replay
        # path — so the read falls through to `get`. The id is minted by whoever
        # caught the failure, including inside the apply worker, so a replayed
        # IPC event must not write a second row.
        with self._connections.connection() as conn:
            conn.execute(
                "INSERT INTO incidents ("
                " id, project_id, run_id, task_id, occurred_at, severity, error_code,"
                " error_subtype, component, operation, user_message,"
                " technical_summary, retryable, database_invalidated, code_version,"
                " runtime_versions_json, diagnostic_context_json, log_artifact_uri) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s, %s) ON CONFLICT (id) DO NOTHING",
                (
                    incident.id,
                    incident.project_id,
                    incident.run_id,
                    incident.task_id,
                    incident.occurred_at,
                    incident.severity,
                    incident.error_code,
                    incident.error_subtype,
                    incident.component,
                    incident.operation,
                    incident.user_message,
                    incident.technical_summary,
                    incident.retryable,
                    incident.database_invalidated,
                    incident.code_version,
                    Jsonb(incident.runtime_versions),
                    Jsonb(incident.diagnostic_context),
                    incident.log_artifact_uri,
                ),
            )
        return self.get(incident.id)

    def get(self, incident_id: str) -> IncidentRecord:
        row = self._one(
            f"SELECT {_COLUMNS} FROM incidents WHERE id = %s", (incident_id,)
        )
        if row is None:
            raise NotFoundError(f"incident {incident_id} not found")
        return row

    def list_for_run(self, run_id: str) -> list[IncidentRecord]:
        return self._all(
            f"SELECT {_COLUMNS} FROM incidents WHERE run_id = %s "
            f"ORDER BY {_ORDER_NEWEST}",
            (run_id,),
        )

    def list_for_project(
        self, project_id: str, *, limit: int = 50, before: tuple[Any, ...] | None = None
    ) -> list[IncidentRecord]:
        """Keyset pagination, not OFFSET — an OFFSET page shifts when a new
        incident lands mid-scroll.

        The row-value comparison needs no casts and no timestamp normalisation.
        The baseline needs `?::UUID` because DuckDB refuses a VARCHAR parameter
        inside a row-value comparison against a UUID column, and `_naive_utc` on
        both cursor timestamps for the local-wall-clock reason above. psycopg
        sends a UUID as a UUID and a TIMESTAMPTZ as an instant.
        """
        params: list[Any] = [project_id]
        cursor_clause = ""
        if before is not None:
            cursor_clause = " AND (occurred_at, created_at, id) < (%s, %s, %s)"
            params.extend(before)
        params.append(limit)
        return self._all(
            f"SELECT {_COLUMNS} FROM incidents WHERE project_id = %s"
            f"{cursor_clause} ORDER BY {_ORDER_NEWEST} LIMIT %s",
            tuple(params),
        )

    def root_for_run(self, run_id: str) -> IncidentRecord | None:
        """Three tiers, tried in order. A failed run does not always contain a
        `fatal`: preparation failures, project-open errors and worker crashes all
        produce runs whose incidents are only `error`."""
        for where in ("severity = 'fatal'", "task_id IS NULL", "severity = 'error'"):
            found = self._one(
                f"SELECT {_COLUMNS} FROM incidents WHERE run_id = %s AND {where} "
                f"ORDER BY {_ORDER_OLDEST} LIMIT 1",
                (run_id,),
            )
            if found is not None:
                return found
        return None

    def delete_for_project(self, project_id: str) -> int:
        # One statement where the baseline needs two: it SELECTs the ids only to
        # count them, because DuckDB's rowcount is not reliable for DELETE.
        with self._connections.connection() as conn:
            cur = conn.execute(
                "DELETE FROM incidents WHERE project_id = %s", (project_id,)
            )
            return cur.rowcount

    # -- internals ---------------------------------------------------

    def _one(self, query: str, params: tuple[Any, ...]) -> IncidentRecord | None:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(query, params)
            row = cur.fetchone()
        return None if row is None else _row(row)

    def _all(self, query: str, params: tuple[Any, ...]) -> list[IncidentRecord]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(query, params)
            return [_row(r) for r in cur.fetchall()]


__all__ = ["PostgresIncidentRepository"]
