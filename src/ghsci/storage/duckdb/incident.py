"""DuckDB ``IncidentRepository`` — global ``incidents`` table."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import duckdb

from ghsci.storage.duckdb._shared import (
    aware,
    coerce_json,
    fetch_all_dicts,
    fetch_one_dict,
)
from ghsci.storage.errors import NotFoundError
from ghsci.storage.interfaces.incident import IncidentRecord, IncidentWrite

_COLUMNS = (
    "id, project_id, run_id, task_id, occurred_at, severity, error_code, "
    "error_subtype, component, operation, user_message, technical_summary, "
    "retryable, database_invalidated, code_version, runtime_versions_json, "
    "diagnostic_context_json, log_artifact_uri, created_at"
)

# Newest first for listing; oldest first for root derivation. ``id`` is the
# final key in both so the order is TOTAL — timestamps collide, and a keyset
# page boundary that cannot break a tie will duplicate or skip a row.
_ORDER_NEWEST = "occurred_at DESC, created_at DESC, id DESC"
_ORDER_OLDEST = "occurred_at ASC, created_at ASC, id ASC"


def _row_from_dict(d: dict[str, Any]) -> IncidentRecord:
    return IncidentRecord(
        id=str(d["id"]),
        project_id=str(d["project_id"]),
        run_id=str(d["run_id"]) if d["run_id"] is not None else None,
        task_id=str(d["task_id"]) if d["task_id"] is not None else None,
        occurred_at=aware(d["occurred_at"]),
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
        runtime_versions=coerce_json(d["runtime_versions_json"]) or {},
        diagnostic_context=coerce_json(d["diagnostic_context_json"]) or {},
        log_artifact_uri=d["log_artifact_uri"],
        created_at=aware(d["created_at"]),
    )


def _naive_utc(value: datetime) -> datetime:
    """Bind an aware datetime to a DuckDB ``TIMESTAMP`` without shifting it.

    ``TIMESTAMP`` is timezone-naive, and DuckDB converts an aware value to the
    *host's local wall clock* before storing it, then returns it naive. Written
    12:00Z on a UTC+2 host, an incident came back as 14:00 — and re-attaching
    UTC on read turned that into 14:00Z, still wrong by the local offset. Every
    other adapter avoids this by binding naive values; incidents bound
    ``FailureEnvelope.occurred_at``, which is aware. Normalizing to UTC first
    makes the stored wall clock UTC, which is what :func:`aware` then asserts on
    the way out. Caught by tests/contract/test_incident_repository_contract.py.
    """

    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


class DuckdbIncidentRepository:
    """Append-only. Rows are inserted once and never updated, which is what
    makes plain secondary indexes safe on this table (see the migration)."""

    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def record(self, incident: IncidentWrite) -> IncidentRecord:
        # ON CONFLICT DO NOTHING: the id is minted by whoever caught the failure,
        # including inside the apply worker, so a replayed IPC event must not
        # write a second row. This makes the WRITE idempotent — the accompanying
        # task/run completion still runs again, which is why the guarantee is
        # "durably idempotent", not "no-op".
        self._con.execute(
            "INSERT INTO incidents ("
            " id, project_id, run_id, task_id, occurred_at, severity, error_code,"
            " error_subtype, component, operation, user_message, technical_summary,"
            " retryable, database_invalidated, code_version, runtime_versions_json,"
            " diagnostic_context_json, log_artifact_uri) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (id) DO NOTHING",
            [
                incident.id,
                incident.project_id,
                incident.run_id,
                incident.task_id,
                _naive_utc(incident.occurred_at),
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
                json.dumps(incident.runtime_versions),
                json.dumps(incident.diagnostic_context),
                incident.log_artifact_uri,
            ],
        )
        return self.get(incident.id)

    def get(self, incident_id: str) -> IncidentRecord:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM incidents WHERE id = ?", [incident_id]
            )
        )
        if row is None:
            raise NotFoundError(f"incident {incident_id} not found")
        return _row_from_dict(row)

    def list_for_run(self, run_id: str) -> list[IncidentRecord]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM incidents WHERE run_id = ? "
                f"ORDER BY {_ORDER_NEWEST}",
                [run_id],
            )
        )
        return [_row_from_dict(r) for r in rows]

    def list_for_project(
        self, project_id: str, *, limit: int = 50, before: tuple[Any, ...] | None = None
    ) -> list[IncidentRecord]:
        """Keyset pagination, not OFFSET.

        The cursor compares the whole ``(occurred_at, created_at, id)`` tuple in
        one row-value comparison, which matches ``ORDER BY`` exactly. An OFFSET
        page would silently shift when a new incident lands mid-scroll.
        """
        params: list[Any] = [project_id]
        cursor_clause = ""
        if before is not None:
            # ``?::UUID`` on the id, not a bare ``?``. DuckDB coerces a lone
            # VARCHAR parameter to UUID for an equality test, but refuses inside
            # a row-value comparison:
            #   Cannot compare values of type STRUCT(TIMESTAMP, TIMESTAMP, UUID)
            #   and type STRUCT(TIMESTAMP, TIMESTAMP, VARCHAR)
            # Casting the parameter rather than the column keeps the comparison
            # on the column's own type.
            #
            # The two timestamps go through ``_naive_utc`` for the same reason
            # the INSERT does: a cursor read back from a prior page is aware, and
            # binding it aware shifts it to local wall clock. On a UTC+2 host
            # that put the cursor two hours in the *future*, so the comparison
            # matched every row and the next page repeated the previous one.
            cursor_clause = " AND (occurred_at, created_at, id) < (?, ?, ?::UUID)"
            occurred_at, created_at, incident_id = before
            params.extend(
                [
                    _naive_utc(occurred_at)
                    if isinstance(occurred_at, datetime)
                    else occurred_at,
                    _naive_utc(created_at)
                    if isinstance(created_at, datetime)
                    else created_at,
                    incident_id,
                ]
            )
        params.append(limit)
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM incidents WHERE project_id = ?"
                f"{cursor_clause} ORDER BY {_ORDER_NEWEST} LIMIT ?",
                params,
            )
        )
        return [_row_from_dict(r) for r in rows]

    def root_for_run(self, run_id: str) -> IncidentRecord | None:
        """Three tiers, tried in order.

        A failed run does not always contain a ``fatal``: preparation failures,
        project-open errors and worker crashes all produce runs whose incidents
        are only ``error``. Without the fallbacks, diagnostics for those runs
        would have no root to point at.
        """
        for where in (
            "severity = 'fatal'",
            "task_id IS NULL",
            "severity = 'error'",
        ):
            row = fetch_one_dict(
                self._con.execute(
                    f"SELECT {_COLUMNS} FROM incidents WHERE run_id = ? AND {where} "
                    f"ORDER BY {_ORDER_OLDEST} LIMIT 1",
                    [run_id],
                )
            )
            if row is not None:
                return _row_from_dict(row)
        return None

    def delete_for_project(self, project_id: str) -> int:
        rows = fetch_all_dicts(
            self._con.execute(
                "SELECT id FROM incidents WHERE project_id = ?", [project_id]
            )
        )
        self._con.execute("DELETE FROM incidents WHERE project_id = ?", [project_id])
        return len(rows)


__all__ = ["DuckdbIncidentRepository"]
