"""DuckDB ``RunRepository`` — global ``runs`` table."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.storage.duckdb._shared import coerce_json, fetch_all_dicts, fetch_one_dict
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId, ScenarioId
from ghsci.storage.interfaces.run import RunKind, RunRow, RunStatus

_COLUMNS = (
    "id, project_id, config_snapshot_id, kind, intent_json, scenario_id, status, "
    "started_at, completed_at, error, created_by, code_version, trace_context, "
    "created_at"
)


def _row_from_dict(d: dict[str, Any]) -> RunRow:
    return RunRow(
        id=RunId(d["id"]),
        project_id=ProjectId(d["project_id"]),
        config_snapshot_id=ConfigSnapshotId(d["config_snapshot_id"]),
        kind=d["kind"],
        intent_json=coerce_json(d["intent_json"]) or {},
        scenario_id=ScenarioId(d["scenario_id"])
        if d["scenario_id"] is not None
        else None,
        status=d["status"],
        started_at=d["started_at"],
        completed_at=d["completed_at"],
        error=d["error"],
        created_by=d["created_by"],
        code_version=d["code_version"],
        trace_context=d["trace_context"],
        created_at=d["created_at"],
    )


class DuckdbRunRepository:
    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        self._con = con

    def open_run(
        self,
        *,
        project_id: ProjectId,
        config_snapshot_id: ConfigSnapshotId,
        kind: RunKind,
        intent_json: dict[str, Any],
        scenario_id: ScenarioId | None,
        created_by: str,
        code_version: str,
        trace_context: str | None = None,
    ) -> RunRow:
        run_id = uuid4()
        now = datetime.now(UTC)
        self._con.execute(
            "INSERT INTO runs "
            "(id, project_id, config_snapshot_id, kind, intent_json, scenario_id, "
            " status, created_by, code_version, trace_context, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
            [
                run_id,
                project_id,
                config_snapshot_id,
                kind,
                json.dumps(intent_json),
                scenario_id,
                created_by,
                code_version,
                trace_context,
                now,
            ],
        )
        return self.get(RunId(run_id))

    def mark_run_running(self, run_id: RunId, *, started_at: datetime) -> RunRow:
        self._con.execute(
            "UPDATE runs SET status = 'running', started_at = ? WHERE id = ?",
            [started_at, run_id],
        )
        return self.get(run_id)

    def complete_run(
        self,
        run_id: RunId,
        *,
        status: RunStatus,
        completed_at: datetime,
        error: str | None = None,
    ) -> RunRow:
        self._con.execute(
            "UPDATE runs SET status = ?, completed_at = ?, error = ? WHERE id = ?",
            [status, completed_at, error, run_id],
        )
        return self.get(run_id)

    def get(self, run_id: RunId) -> RunRow:
        row = fetch_one_dict(
            self._con.execute(f"SELECT {_COLUMNS} FROM runs WHERE id = ?", [run_id])
        )
        if row is None:
            raise NotFoundError(f"run {run_id} not found")
        return _row_from_dict(row)

    def open_run_if_none_in_flight(
        self,
        *,
        project_id: ProjectId,
        config_snapshot_id: ConfigSnapshotId,
        kind: RunKind,
        intent_json: dict[str, Any],
        scenario_id: ScenarioId | None,
        created_by: str,
        code_version: str,
        trace_context: str | None = None,
    ) -> tuple[RunRow, bool]:
        from ghsci.storage.duckdb.transactions import atomic

        with atomic(self._con):
            existing = self.find_in_flight(project_id, scenario_id)
            if existing is not None:
                return existing, False
            run_id = uuid4()
            now = datetime.now(UTC)
            self._con.execute(
                "INSERT INTO runs "
                "(id, project_id, config_snapshot_id, kind, intent_json, "
                " scenario_id, status, created_by, code_version, "
                " trace_context, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
                [
                    run_id,
                    project_id,
                    config_snapshot_id,
                    kind,
                    json.dumps(intent_json),
                    scenario_id,
                    created_by,
                    code_version,
                    trace_context,
                    now,
                ],
            )
        return self.get(RunId(run_id)), True

    def find_in_flight(
        self, project_id: ProjectId, scenario_id: ScenarioId | None
    ) -> RunRow | None:
        if scenario_id is None:
            sql = (
                f"SELECT {_COLUMNS} FROM runs WHERE project_id = ? "
                "AND scenario_id IS NULL AND status IN ('pending', 'running') "
                "ORDER BY created_at DESC LIMIT 1"
            )
            row = fetch_one_dict(self._con.execute(sql, [project_id]))
        else:
            sql = (
                f"SELECT {_COLUMNS} FROM runs WHERE project_id = ? "
                "AND scenario_id = ? AND status IN ('pending', 'running') "
                "ORDER BY created_at DESC LIMIT 1"
            )
            row = fetch_one_dict(self._con.execute(sql, [project_id, scenario_id]))
        return _row_from_dict(row) if row else None

    def find_any_in_flight(self) -> RunRow | None:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM runs WHERE status IN ('pending', 'running') "
                "ORDER BY created_at DESC LIMIT 1"
            )
        )
        return _row_from_dict(row) if row else None

    def list_for_project(
        self, project_id: ProjectId, *, limit: int = 50, kind: RunKind | None = None
    ) -> list[RunRow]:
        kind_clause = "AND kind = ? " if kind is not None else ""
        params: list[Any] = [project_id, *([kind] if kind is not None else []), limit]
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM runs WHERE project_id = ? "
                f"{kind_clause}"
                "ORDER BY created_at DESC LIMIT ?",
                params,
            )
        )
        return [_row_from_dict(r) for r in rows]

    def latest_succeeded(
        self, project_id: ProjectId, *, kind: RunKind | None = None
    ) -> RunRow | None:
        kind_clause = "AND kind = ? " if kind is not None else ""
        params: list[Any] = [project_id, *([kind] if kind is not None else [])]
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM runs WHERE project_id = ? "
                "AND status IN ('succeeded', 'partial_success') "
                f"{kind_clause}"
                "ORDER BY created_at DESC LIMIT 1",
                params,
            )
        )
        return _row_from_dict(row) if row else None

    def reconcile_orphaned(self) -> int:
        cur = self._con.execute(
            "UPDATE runs SET status = 'failed', completed_at = ?, "
            "error = 'orphaned' WHERE status IN ('pending', 'running')",
            [datetime.now(UTC)],
        )
        # DuckDB returns the affected row count via ``rowcount`` on
        # the cursor wrapper. Coerce to int for the Protocol.
        affected = getattr(cur, "rowcount", 0) or 0
        return int(affected)

    def delete_for_project(self, project_id: ProjectId) -> None:
        self._con.execute("DELETE FROM runs WHERE project_id = ?", [str(project_id)])
