"""Postgres ``RunRepository`` — global ``runs`` table."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId, ScenarioId, new_row_id
from ghsci.storage.interfaces.run import RunKind, RunRow, RunStatus
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_COLUMNS = (
    "id, project_id, config_snapshot_id, kind, intent_json, scenario_id, status, "
    "started_at, completed_at, error, created_by, code_version, trace_context, "
    "created_at"
)


def _row(d: dict[str, Any]) -> RunRow:
    return RunRow(
        id=RunId(d["id"]),
        project_id=ProjectId(d["project_id"]),
        config_snapshot_id=ConfigSnapshotId(d["config_snapshot_id"]),
        kind=d["kind"],
        intent_json=json_or(d["intent_json"], {}),
        scenario_id=(
            ScenarioId(d["scenario_id"]) if d["scenario_id"] is not None else None
        ),
        status=d["status"],
        started_at=d["started_at"],
        completed_at=d["completed_at"],
        error=d["error"],
        created_by=d["created_by"],
        code_version=d["code_version"],
        trace_context=d["trace_context"],
        created_at=d["created_at"],
    )


class PostgresRunRepository:
    def __init__(self, connections: PostgresConnections) -> None:
        self._connections = connections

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
        # RETURNING, rather than the baseline's INSERT-then-SELECT. Same row, one
        # round trip, and it cannot read a row some other transaction changed in
        # between — which on a single-writer engine could not happen and here can.
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"INSERT INTO runs (id, project_id, config_snapshot_id, kind, "
                f"intent_json, scenario_id, status, created_by, code_version, "
                f"trace_context, created_at, launcher_lock_key) VALUES "
                f"(%s, %s, %s, %s, %s, %s, "
                f"'pending', %s, %s, %s, %s, %s) RETURNING {_COLUMNS}",
                (
                    new_row_id(),
                    project_id,
                    config_snapshot_id,
                    kind,
                    Jsonb(intent_json),
                    scenario_id,
                    created_by,
                    code_version,
                    trace_context,
                    datetime.now(UTC),
                    self._connections.launcher_lock_key,
                ),
            )
            return _row(_one(cur))

    def mark_run_running(self, run_id: RunId, *, started_at: datetime) -> RunRow:
        return self._update(
            "status = 'running', started_at = %s", (started_at,), run_id
        )

    def complete_run(
        self,
        run_id: RunId,
        *,
        status: RunStatus,
        completed_at: datetime,
        error: str | None = None,
    ) -> RunRow:
        return self._update(
            "status = %s, completed_at = %s, error = %s",
            (status, completed_at, error),
            run_id,
        )

    def get(self, run_id: RunId) -> RunRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(f"SELECT {_COLUMNS} FROM runs WHERE id = %s", (run_id,))
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(f"run {run_id} not found")
        return _row(row)

    def list_for_project(
        self, project_id: ProjectId, *, limit: int = 50, kind: RunKind | None = None
    ) -> list[RunRow]:
        clause = "AND kind = %s " if kind is not None else ""
        params: list[Any] = [project_id, *([kind] if kind is not None else []), limit]
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM runs WHERE project_id = %s {clause}"
                "ORDER BY created_at DESC LIMIT %s",
                params,
            )
            return [_row(r) for r in cur.fetchall()]

    def latest_succeeded(
        self, project_id: ProjectId, *, kind: RunKind | None = None
    ) -> RunRow | None:
        clause = "AND kind = %s " if kind is not None else ""
        params: list[Any] = [project_id, *([kind] if kind is not None else [])]
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM runs WHERE project_id = %s "
                "AND status IN ('succeeded', 'partial_success') "
                f"{clause}ORDER BY created_at DESC LIMIT 1",
                params,
            )
            row = cur.fetchone()
        return _row(row) if row is not None else None

    def reconcile_orphaned(self) -> int:
        """Fail the non-terminal runs whose launcher is provably gone.

        The baseline sweeps every non-terminal row, and can: one process per
        deployment by construction, so "this process is starting" implies
        "every in-flight row is stale". Under a shared server that implication
        is false — another replica's runs are not stale because this one
        restarted — so the sweep demands evidence instead: a run is orphaned
        when no live session holds its launcher's advisory lock. Postgres
        releases session locks on disconnect (kill -9 included), which makes
        `pg_locks` the same kind of witness the baseline's `flock` sidecars
        are. A NULL key (a pre-0005 row) has no witness to consult and sweeps
        as before.

        The key is split classid/objid because that is how a 64-bit advisory
        key is stored: high word in `classid`, low word in `objid`, both
        int4. The bit arithmetic on the column mirrors that split exactly.
        """
        with self._connections.connection() as conn:
            cur = conn.execute(
                "UPDATE runs SET status = 'failed', completed_at = %s, "
                "error = 'orphaned' WHERE status IN ('pending', 'running') "
                "AND (launcher_lock_key IS NULL OR NOT EXISTS ("
                "  SELECT 1 FROM pg_locks l WHERE l.locktype = 'advisory' "
                "  AND l.granted AND l.objsubid = 1 "
                "  AND l.classid = ((launcher_lock_key >> 32) & x'FFFFFFFF'::bigint)::oid "
                "  AND l.objid = (launcher_lock_key & x'FFFFFFFF'::bigint)::oid))",
                (datetime.now(UTC),),
            )
            return cur.rowcount

    def delete_for_project(self, project_id: ProjectId) -> None:
        with self._connections.connection() as conn:
            conn.execute("DELETE FROM runs WHERE project_id = %s", (project_id,))

    # -- internals ---------------------------------------------------

    def _update(
        self, assignments: str, params: tuple[Any, ...], run_id: RunId
    ) -> RunRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"UPDATE runs SET {assignments} WHERE id = %s RETURNING {_COLUMNS}",
                (*params, run_id),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(f"run {run_id} not found")
        return _row(row)


def _one(cur: Any) -> dict[str, Any]:
    row = cur.fetchone()
    assert row is not None, "RETURNING on a successful INSERT always yields a row"
    return dict(row)
