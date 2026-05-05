"""In-memory ``RunRepository``."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId, ScenarioId
from ghsci.storage.interfaces.run import RunKind, RunRow, RunStatus


class InMemoryRunRepository:
    def __init__(self) -> None:
        self._rows: dict[RunId, RunRow] = {}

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
        run_id = RunId(uuid4())
        row = RunRow(
            id=run_id,
            project_id=project_id,
            config_snapshot_id=config_snapshot_id,
            kind=kind,
            intent_json=dict(intent_json),
            scenario_id=scenario_id,
            status="pending",
            created_by=created_by,
            code_version=code_version,
            trace_context=trace_context,
            created_at=datetime.now(UTC),
        )
        self._rows[run_id] = row
        return row

    def mark_run_running(self, run_id: RunId, *, started_at: datetime) -> RunRow:
        row = self.get(run_id)
        new = row.model_copy(update={"status": "running", "started_at": started_at})
        self._rows[run_id] = new
        return new

    def complete_run(
        self,
        run_id: RunId,
        *,
        status: RunStatus,
        completed_at: datetime,
        error: str | None = None,
    ) -> RunRow:
        row = self.get(run_id)
        new = row.model_copy(
            update={"status": status, "completed_at": completed_at, "error": error}
        )
        self._rows[run_id] = new
        return new

    def get(self, run_id: RunId) -> RunRow:
        try:
            return self._rows[run_id]
        except KeyError:
            raise NotFoundError(f"run {run_id} not found") from None

    def find_in_flight(
        self, project_id: ProjectId, scenario_id: ScenarioId | None
    ) -> RunRow | None:
        for row in self._rows.values():
            if (
                row.project_id == project_id
                and row.scenario_id == scenario_id
                and row.status in ("pending", "running")
            ):
                return row
        return None

    def list_for_project(
        self, project_id: ProjectId, *, limit: int = 50
    ) -> list[RunRow]:
        rows = [r for r in self._rows.values() if r.project_id == project_id]
        rows.sort(key=lambda r: r.created_at, reverse=True)
        return rows[:limit]

    def reconcile_orphaned(self) -> int:
        now = datetime.now(UTC)
        count = 0
        for run_id, row in list(self._rows.items()):
            if row.status in ("pending", "running"):
                self._rows[run_id] = row.model_copy(
                    update={
                        "status": "failed",
                        "completed_at": now,
                        "error": "orphaned",
                    }
                )
                count += 1
        return count
