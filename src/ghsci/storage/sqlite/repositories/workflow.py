"""SQLite-backed workflow repositories.

Every ownership transition here is a conditional UPDATE whose row count decides
the winner (ADR D7). The alternative — read, decide, write — is a race in a
process that runs a per-worker reader thread, the dispatch thread and FastAPI
request threads against the same control plane.

Reads of a claimed row happen *inside* the same transaction as the claim, so
"did I win" and "what did I win" cannot disagree.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from ghsci.performance import TaskPerformanceMetrics
from ghsci.redaction import redact_secrets
from ghsci.storage.ids import new_row_id
from ghsci.storage.interfaces.workflow import (
    ActiveWorkflowExistsError,
    ActorActivity,
    AttemptStatus,
    CreatedWorkflow,
    DuplicateIdempotencyKeyError,
    PhaseOutputRow,
    PhaseRunRow,
    PhaseStatus,
    ProjectPhaseStateRow,
    PublicationStatus,
    TaskAttemptRow,
    TaskDownload,
    TaskRunRow,
    TaskStatus,
    WorkflowRunRow,
    WorkflowStatus,
)
from ghsci.storage.sqlite._serde import (
    from_json_text,
    from_timestamp_text,
    require_bool,
    require_timestamp,
    to_bool_int,
    to_json_text,
    to_timestamp_text,
    to_uuid_text,
)
from ghsci.storage.sqlite.transaction import atomic, execute, fetch_all, fetch_one


def _stored(error: str | None) -> str | None:
    """An error as it is kept: every run, phase and task error is written here, is
    an exception's own words, and is read by people who did not start the run."""
    return None if error is None else redact_secrets(error)


_WORKFLOW_COLUMNS = (
    "id, project_id, scenario_id, scenario_key, scope, start_phase, target_phase, "
    "recompute_policy, source_update_mode, "
    "stop_after_phase, status, config_snapshot_id, "
    "workflow_definition_json, "
    "workflow_definition_hash, idempotency_key, request_fingerprint, created_by, "
    "code_version, trace_context, created_at, started_at, completed_at, error"
)
_PHASE_COLUMNS = (
    "id, workflow_run_id, phase_key, phase_version, position, status, "
    "desired_input_fingerprint, actual_input_fingerprint, generation, "
    "reused_output_id, publication_status, publication_attempts, "
    "relaunch_attempts, artifact_manifest_json, warning_count, "
    "warning_summary_json, started_at, completed_at, error, created_at"
)
_TASK_COLUMNS = (
    "id, phase_run_id, task_key, task_kind, node_ref, required, status, "
    "current_attempt_number, "
    "canonical_output_reference, started_at, completed_at, error, created_at"
)
_TASK_SELECT = (
    "t.*, p.performance_json AS performance_json, "
    "d.bytes_done AS bytes_done, d.bytes_total AS bytes_total"
)
_TASK_FROM = (
    "task_runs t "
    "LEFT JOIN task_run_performance p ON p.task_run_id = t.id "
    "LEFT JOIN task_run_downloads d ON d.task_run_id = t.id"
)
_ATTEMPT_COLUMNS = (
    "id, task_run_id, attempt_number, execution_token, process_boot_id, worker_pid, "
    "status, started_at, completed_at, error, diagnostics_log_uri"
)
_OUTPUT_COLUMNS = (
    "id, project_id, scenario_id, scenario_key, phase_key, phase_version, "
    "generation, phase_run_id, input_fingerprint, semantic_fingerprint, "
    "upstream_output_ids_json, artifact_manifest_json, validation_result_json, "
    "created_at"
)
_STATE_COLUMNS = (
    "project_id, scenario_key, phase_key, current_output_id, generation, "
    "input_fingerprint, stale_since, invalidated_by_output_id, invalidation_reason, "
    "updated_at"
)


#: The verdicts that end a phase short of its work.
_STOPPED_PHASE_STATUSES = frozenset({"failed", "cancelled", "unavailable"})
#: A step that has begun and not settled, and one that has not begun.
_BEGUN = "'running', 'cancelling'"
_UNBEGUN = "'pending', 'blocked', 'ready'"


class SqliteWorkflowRepository:
    """Workflow, phase, task and attempt lifecycle."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    # --- Workflow ---------------------------------------------------

    def create_workflow(self, row: WorkflowRunRow) -> WorkflowRunRow:
        with atomic(self._con):
            if row.idempotency_key is not None:
                existing = fetch_one(
                    self._con,
                    f"SELECT {_WORKFLOW_COLUMNS} FROM workflow_runs "
                    "WHERE project_id = ? AND idempotency_key = ?",
                    (to_uuid_text(row.project_id), row.idempotency_key),
                )
                if existing is not None:
                    # Same key, same request: return the original rather than
                    # minting a second workflow. This is what makes a retried
                    # POST safe, and it survives a restart because the record is
                    # the workflow row itself.
                    if existing["request_fingerprint"] == row.request_fingerprint:
                        return _to_workflow(existing)
                    raise DuplicateIdempotencyKeyError(
                        f"idempotency key {row.idempotency_key!r} was used for a "
                        "different request"
                    )
            try:
                self._con.execute(
                    f"INSERT INTO workflow_runs ({_WORKFLOW_COLUMNS}) VALUES "
                    "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                    "?, ?, ?)",
                    (
                        to_uuid_text(row.id),
                        to_uuid_text(row.project_id),
                        to_uuid_text(row.scenario_id),
                        row.scenario_key,
                        row.scope,
                        row.start_phase,
                        row.target_phase,
                        row.recompute_policy,
                        row.source_update_mode,
                        to_bool_int(row.stop_after_phase),
                        row.status,
                        to_uuid_text(row.config_snapshot_id),
                        to_json_text(row.workflow_definition_json),
                        row.workflow_definition_hash,
                        row.idempotency_key,
                        row.request_fingerprint,
                        row.created_by,
                        row.code_version,
                        row.trace_context,
                        to_timestamp_text(row.created_at),
                        to_timestamp_text(row.started_at),
                        to_timestamp_text(row.completed_at),
                        row.error,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                # The partial unique index is the guarantee; this only turns it
                # into a typed error. A read-before-write check would leave a
                # window the index closes.
                #
                # Matched on the COLUMNS, not the index name: SQLite reports
                # "UNIQUE constraint failed: workflow_runs.project_id,
                # workflow_runs.scenario_key" and never names the index, so a
                # match on ux_active_project_workflow silently falls through to
                # a bare IntegrityError.
                message = str(exc)
                if "workflow_runs.scenario_key" in message:
                    raise ActiveWorkflowExistsError(
                        f"a workflow is already in flight for project {row.project_id}"
                    ) from exc
                if "workflow_runs.idempotency_key" in message:
                    raise DuplicateIdempotencyKeyError(message) from exc
                raise
            return row

    def create_workflow_with_phases(
        self, row: WorkflowRunRow, phases: list[PhaseRunRow]
    ) -> CreatedWorkflow:
        """Create the durable request and its immutable plan in one commit."""

        with atomic(self._con):
            stored = self.create_workflow(row)
            if stored.id != row.id:
                return CreatedWorkflow(
                    stored, self.list_phases(stored.id), created=False
                )
            self.create_phases(phases)
            return CreatedWorkflow(stored, phases, created=True)

    def get_workflow(self, workflow_run_id: str) -> WorkflowRunRow | None:
        row = fetch_one(
            self._con,
            f"SELECT {_WORKFLOW_COLUMNS} FROM workflow_runs WHERE id = ?",
            (to_uuid_text(workflow_run_id),),
        )
        return None if row is None else _to_workflow(row)

    def find_active_workflow(
        self, project_id: str, scenario_key: str
    ) -> WorkflowRunRow | None:
        row = fetch_one(
            self._con,
            f"SELECT {_WORKFLOW_COLUMNS} FROM workflow_runs "
            "WHERE project_id = ? AND scenario_key = ? "
            "AND status IN ('pending', 'running', 'cancelling')",
            (to_uuid_text(project_id), scenario_key),
        )
        return None if row is None else _to_workflow(row)

    def list_non_terminal_workflows(self) -> list[WorkflowRunRow]:
        rows = fetch_all(
            self._con,
            f"SELECT {_WORKFLOW_COLUMNS} FROM workflow_runs "
            "WHERE status IN ('pending', 'running', 'cancelling') "
            "ORDER BY created_at",
        )
        return [_to_workflow(r) for r in rows]

    def list_actor_activity(self) -> list[ActorActivity]:
        """One ``GROUP BY`` for the whole plane — see the Protocol.

        No index on ``(created_by, created_at)``: this is a full aggregate read
        by an administrator, not a hot path, and the table is bounded by how
        many workflows the deployment has ever run on live projects. Add one if
        that stops being true.
        """

        rows = fetch_all(
            self._con,
            "SELECT created_by, COUNT(*) AS workflow_runs, "
            "MAX(created_at) AS last_run_at FROM workflow_runs "
            "GROUP BY created_by",
        )
        return [
            ActorActivity(
                created_by=row["created_by"],
                workflow_runs=row["workflow_runs"],
                last_run_at=from_timestamp_text(row["last_run_at"]),
            )
            for row in rows
        ]

    def last_completed_at_by_project(self, scenario_key: str) -> dict[str, datetime]:
        rows = fetch_all(
            self._con,
            "SELECT project_id, MAX(completed_at) AS completed_at FROM workflow_runs "
            "WHERE scenario_key = ? AND completed_at IS NOT NULL GROUP BY project_id",
            (scenario_key,),
        )
        return {
            row["project_id"]: completed
            for row in rows
            if (completed := from_timestamp_text(row["completed_at"])) is not None
        }

    def get_latest_workflow(
        self, project_id: str, scenario_key: str
    ) -> WorkflowRunRow | None:
        row = fetch_one(
            self._con,
            f"SELECT {_WORKFLOW_COLUMNS} FROM workflow_runs "
            "WHERE project_id = ? AND scenario_key = ? "
            # UUIDv4 identifiers carry no temporal ordering. ``rowid`` makes
            # same-timestamp inserts deterministic and reflects the actual
            # append order of this single-node control plane.
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (to_uuid_text(project_id), scenario_key),
        )
        return None if row is None else _to_workflow(row)

    def list_workflows(
        self, project_id: str, scenario_key: str, *, limit: int
    ) -> list[WorkflowRunRow]:
        rows = fetch_all(
            self._con,
            f"SELECT {_WORKFLOW_COLUMNS} FROM workflow_runs "
            "WHERE project_id = ? AND scenario_key = ? "
            # Same order as ``get_latest_workflow``: its row is this list's first.
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (to_uuid_text(project_id), scenario_key, limit),
        )
        return [_to_workflow(row) for row in rows]

    def list_removable(self, project_id: str, scenario_key: str) -> set[str]:
        pid = to_uuid_text(project_id)
        latest = self.get_latest_workflow(project_id, scenario_key)
        rows = fetch_all(
            self._con,
            "WITH serving(output_id) AS ("
            "  SELECT current_output_id FROM project_phase_state WHERE project_id = :pid"
            "), held(output_id) AS ("
            "  SELECT output_id FROM serving"
            "  UNION SELECT invalidated_by_output_id FROM project_phase_state"
            "    WHERE project_id = :pid AND invalidated_by_output_id IS NOT NULL"
            "  UNION SELECT upstream.value FROM phase_outputs o"
            "    JOIN serving ON serving.output_id = o.id"
            "    JOIN json_each(o.upstream_output_ids_json) upstream"
            "  UNION SELECT p.reused_output_id FROM phase_runs p"
            "    WHERE p.reused_output_id IS NOT NULL"
            ") "
            "SELECT w.id FROM workflow_runs w "
            "WHERE w.project_id = :pid AND w.scenario_key = :scenario "
            "AND w.status NOT IN ('pending', 'running', 'cancelling') "
            "AND w.id <> :latest "
            "AND NOT EXISTS (SELECT 1 FROM phase_runs p "
            "  JOIN phase_outputs o ON o.phase_run_id = p.id "
            "  JOIN held ON held.output_id = o.id WHERE p.workflow_run_id = w.id) "
            # Its pending invalidations would go with it, and leave the phases they
            # hold back out of date for good.
            "AND NOT EXISTS (SELECT 1 FROM workflow_phase_invalidations i "
            "  WHERE i.workflow_run_id = w.id)",
            {
                "pid": pid,
                "scenario": scenario_key,
                "latest": latest.id if latest else "",
            },
        )
        return {row["id"] for row in rows}

    def delete_workflows(
        self, project_id: str, scenario_key: str, *, only: str | None = None
    ) -> int:
        with atomic(self._con):
            ids = self.list_removable(project_id, scenario_key)
            if only is not None:
                ids &= {str(to_uuid_text(only))}
            doomed = (to_json_text(sorted(ids)),)
            phases = (
                "SELECT id FROM phase_runs WHERE workflow_run_id IN "
                "(SELECT value FROM json_each(?))"
            )
            # Neither incidents nor outputs go with the workflow: the first name it
            # without a foreign key, the second restrict it.
            execute(
                self._con, f"DELETE FROM incidents WHERE run_id IN ({phases})", doomed
            )
            execute(
                self._con,
                f"DELETE FROM phase_outputs WHERE phase_run_id IN ({phases})",
                doomed,
            )
            return execute(
                self._con,
                "DELETE FROM workflow_runs WHERE id IN "
                "(SELECT value FROM json_each(?))",
                doomed,
            )

    def set_workflow_status(
        self,
        workflow_run_id: str,
        *,
        status: WorkflowStatus,
        expected: WorkflowStatus | None = None,
        error: str | None = None,
        completed_at: datetime | None = None,
        started_at: datetime | None = None,
    ) -> bool:
        clauses = ["status = ?"]
        params: list[Any] = [status]
        if error is not None:
            clauses.append("error = ?")
            params.append(_stored(error))
        if completed_at is not None:
            clauses.append("completed_at = ?")
            params.append(to_timestamp_text(completed_at))
        if started_at is not None:
            clauses.append("started_at = ?")
            params.append(to_timestamp_text(started_at))
        where = "id = ?"
        params.append(to_uuid_text(workflow_run_id))
        if expected is not None:
            where += " AND status = ?"
            params.append(expected)
        return (
            execute(
                self._con,
                f"UPDATE workflow_runs SET {', '.join(clauses)} WHERE {where}",
                tuple(params),
            )
            == 1
        )

    def request_cancel(self, workflow_run_id: str) -> bool:
        return (
            execute(
                self._con,
                "UPDATE workflow_runs SET status = 'cancelling' WHERE id = ? "
                "AND status IN ('pending', 'running', 'cancelling')",
                (to_uuid_text(workflow_run_id),),
            )
            == 1
        )

    # --- Advancement claim ------------------------------------------

    def claim_advance(
        self, workflow_run_id: str, *, token: str, boot_id: str, now: datetime
    ) -> bool:
        return (
            execute(
                self._con,
                "UPDATE workflow_runs SET advance_token = ?, advance_boot_id = ?, "
                "advance_claimed_at = ? WHERE id = ? "
                "AND status IN ('pending', 'running', 'cancelling') "
                "AND advance_token IS NULL",
                (token, boot_id, to_timestamp_text(now), to_uuid_text(workflow_run_id)),
            )
            == 1
        )

    def release_advance(self, workflow_run_id: str, *, token: str) -> bool:
        return (
            execute(
                self._con,
                "UPDATE workflow_runs SET advance_token = NULL, "
                "advance_boot_id = NULL, advance_claimed_at = NULL "
                "WHERE id = ? AND advance_token = ?",
                (to_uuid_text(workflow_run_id), token),
            )
            == 1
        )

    def clear_stale_advance_claims(self, *, current_boot_id: str) -> int:
        """A claim held by a dead process would block its workflow forever.

        The NULL arm is not redundant: ``advance_boot_id`` is nullable, and in
        SQL ``NULL <> 'boot'`` is NULL, not true — so a claim with no boot id
        would match nothing here and wedge its workflow permanently. Today only
        ``claim_advance`` writes ``advance_token`` and it always writes both, so
        this covers a state the schema allows rather than one that occurs.
        """

        return execute(
            self._con,
            "UPDATE workflow_runs SET advance_token = NULL, advance_boot_id = NULL, "
            "advance_claimed_at = NULL "
            "WHERE advance_token IS NOT NULL "
            "AND (advance_boot_id IS NULL OR advance_boot_id <> ?)",
            (current_boot_id,),
        )

    # --- Phases -----------------------------------------------------

    def create_phases(self, rows: list[PhaseRunRow]) -> None:
        with atomic(self._con):
            self._con.executemany(
                f"INSERT INTO phase_runs ({_PHASE_COLUMNS}) VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        to_uuid_text(r.id),
                        to_uuid_text(r.workflow_run_id),
                        r.phase_key,
                        r.phase_version,
                        r.position,
                        r.status,
                        r.desired_input_fingerprint,
                        r.actual_input_fingerprint,
                        r.generation,
                        to_uuid_text(r.reused_output_id),
                        r.publication_status,
                        r.publication_attempts,
                        r.relaunch_attempts,
                        to_json_text(r.artifact_manifest_json),
                        r.warning_count,
                        to_json_text(r.warning_summary_json),
                        to_timestamp_text(r.started_at),
                        to_timestamp_text(r.completed_at),
                        r.error,
                        to_timestamp_text(r.created_at),
                    )
                    for r in rows
                ],
            )

    def list_phases(self, workflow_run_id: str) -> list[PhaseRunRow]:
        rows = fetch_all(
            self._con,
            f"SELECT {_PHASE_COLUMNS} FROM phase_runs WHERE workflow_run_id = ? "
            "ORDER BY position",
            (to_uuid_text(workflow_run_id),),
        )
        return [_to_phase(r) for r in rows]

    def get_phase(self, phase_run_id: str) -> PhaseRunRow | None:
        row = fetch_one(
            self._con,
            f"SELECT {_PHASE_COLUMNS} FROM phase_runs WHERE id = ?",
            (to_uuid_text(phase_run_id),),
        )
        return None if row is None else _to_phase(row)

    def set_phase_ready(self, phase_run_id: str) -> bool:
        return (
            execute(
                self._con,
                "UPDATE phase_runs SET status = 'ready' WHERE id = ? "
                "AND status IN ('pending', 'blocked') "
                "AND EXISTS (SELECT 1 FROM workflow_runs w "
                "WHERE w.id = phase_runs.workflow_run_id "
                "AND w.status IN ('pending', 'running'))",
                (to_uuid_text(phase_run_id),),
            )
            == 1
        )

    def reset_phase_for_resume(self, phase_run_id: str) -> bool:
        # No 'cancelling' here: recovery settles a cancelling workflow's
        # phases to cancelled — resetting one to ready is how a restart used
        # to resurrect work the user had already stopped.
        return (
            execute(
                self._con,
                "UPDATE phase_runs SET status = 'ready', completed_at = NULL, "
                "error = NULL WHERE id = ? AND status IN ('ready', 'running')",
                (to_uuid_text(phase_run_id),),
            )
            == 1
        )

    def claim_phase_start(
        self, phase_run_id: str, *, now: datetime, fingerprint: str | None
    ) -> bool:
        return (
            execute(
                self._con,
                "UPDATE phase_runs SET status = 'running', started_at = ?, "
                "actual_input_fingerprint = ? WHERE id = ? AND status = 'ready'",
                (to_timestamp_text(now), fingerprint, to_uuid_text(phase_run_id)),
            )
            == 1
        )

    def complete_phase(
        self,
        phase_run_id: str,
        *,
        status: PhaseStatus,
        now: datetime,
        error: str | None = None,
        warning_count: int = 0,
        warning_summary_json: dict[str, Any] | None = None,
    ) -> bool:
        with atomic(self._con):
            won = (
                execute(
                    self._con,
                    "UPDATE phase_runs SET status = ?, completed_at = ?, error = ?, "
                    "warning_count = ?, warning_summary_json = ? "
                    "WHERE id = ? AND status NOT IN "
                    "('succeeded', 'failed', 'cancelled', 'skipped', 'unavailable')",
                    (
                        status,
                        to_timestamp_text(now),
                        _stored(error),
                        warning_count,
                        to_json_text(warning_summary_json),
                        to_uuid_text(phase_run_id),
                    ),
                )
                == 1
            )
            if won and status in _STOPPED_PHASE_STATUSES:
                self._settle_unfinished_tasks(
                    phase_run_id, cancelled=status == "cancelled", now=now
                )
            return won

    def _settle_unfinished_tasks(
        self, phase_run_id: str, *, cancelled: bool, now: datetime
    ) -> None:
        """A phase that stopped runs nothing more: settle what it left unfinished.

        Several paths end a phase short (its worker died, it could not be
        relaunched, its launcher raised, a restart found it mid-cancel) and only
        the first settled the steps. The others left a step ``running`` under a
        ``failed`` phase for good, which every reader showed as still at work.
        Done here, in the phase's own transaction, no path can forget it.

        A step that had begun did not finish (``failed``); one that had not begun
        did not run (``skipped``); under a cancelled phase both are ``cancelled``.
        Their open attempts are closed (``cancelled`` with the phase, else
        ``interrupted``), so a late answer from one is refused as any answer for a
        settled step is. It settles what the phase holds at this moment: an
        executor that outlives the verdict is its launcher's to stop.
        """
        phase = to_uuid_text(phase_run_id)
        at = to_timestamp_text(now)
        self._con.execute(
            "UPDATE task_attempts SET status = ?, completed_at = ? "
            "WHERE status IN ('starting', 'running') AND task_run_id IN ("
            "  SELECT id FROM task_runs WHERE phase_run_id = ?)",
            ("cancelled" if cancelled else "interrupted", at, phase),
        )
        for begun, settled, reason in (
            (True, "failed", "the phase stopped before this step finished"),
            (False, "skipped", "the phase stopped before this step started"),
        ):
            self._con.execute(
                "UPDATE task_runs SET status = ?, completed_at = ?, "
                "error = COALESCE(error, ?) "
                f"WHERE phase_run_id = ? AND status IN ({_BEGUN if begun else _UNBEGUN})",
                (
                    "cancelled" if cancelled else settled,
                    at,
                    None if cancelled else reason,
                    phase,
                ),
            )

    def set_publication_status(
        self,
        phase_run_id: str,
        *,
        status: PublicationStatus,
        expected: PublicationStatus | None = None,
    ) -> bool:
        params: list[Any] = [status, to_uuid_text(phase_run_id)]
        where = "id = ?"
        if expected is not None:
            where += " AND publication_status = ?"
            params.append(expected)
        return (
            execute(
                self._con,
                f"UPDATE phase_runs SET publication_status = ? WHERE {where}",
                tuple(params),
            )
            == 1
        )

    def list_unresolved_publications(self) -> list[PhaseRunRow]:
        rows = fetch_all(
            self._con,
            f"SELECT {_PHASE_COLUMNS} FROM phase_runs "
            "WHERE publication_status IN ('pending', 'marker_committed')",
        )
        return [_to_phase(r) for r in rows]

    def count_task_stats(self, workflow_run_id: str) -> dict[str, tuple[int, int]]:
        rows = fetch_all(
            self._con,
            "SELECT t.phase_run_id AS phase_run_id, COUNT(*) AS total, "
            "SUM(CASE WHEN t.status = 'succeeded' THEN 1 ELSE 0 END) AS done "
            "FROM task_runs t JOIN phase_runs p ON p.id = t.phase_run_id "
            "WHERE p.workflow_run_id = ? GROUP BY t.phase_run_id",
            (to_uuid_text(workflow_run_id),),
        )
        return {
            row["phase_run_id"]: (int(row["total"]), int(row["done"] or 0))
            for row in rows
        }

    def increment_publication_attempts(self, phase_run_id: str) -> int:
        return self._increment(phase_run_id, column="publication_attempts")

    def increment_relaunch_attempts(self, phase_run_id: str) -> int:
        return self._increment(phase_run_id, column="relaunch_attempts")

    def _increment(self, phase_run_id: str, *, column: str) -> int:
        # Column names come from the two callers above, never from input.
        row = fetch_one(
            self._con,
            f"UPDATE phase_runs SET {column} = {column} + 1 "
            f"WHERE id = ? RETURNING {column}",
            (to_uuid_text(phase_run_id),),
        )
        return 0 if row is None else int(row[column])

    # --- Tasks ------------------------------------------------------

    def create_tasks(
        self, rows: list[TaskRunRow], edges: list[tuple[str, str]]
    ) -> None:
        if not rows:
            return
        with atomic(self._con):
            phase_ids = {row.phase_run_id for row in rows}
            if len(phase_ids) != 1:
                raise ValueError("one task DAG cannot span multiple phase runs")
            phase_run_id = next(iter(phase_ids))
            existing = self.list_tasks(phase_run_id)
            if existing:
                planned_shape = {
                    (row.id, row.task_key, row.task_kind, row.node_ref, row.required)
                    for row in rows
                }
                stored_shape = {
                    (row.id, row.task_key, row.task_kind, row.node_ref, row.required)
                    for row in existing
                }
                planned_edges = {
                    (to_uuid_text(task_id), to_uuid_text(dependency_id))
                    for task_id, dependency_id in edges
                }
                stored_edges = set(self.list_dependencies(phase_run_id))
                if planned_shape != stored_shape or planned_edges != stored_edges:
                    raise ValueError(
                        "replanned task DAG differs from the phase's durable DAG; "
                        "bump the phase implementation version before changing its plan"
                    )
                return
            self._con.executemany(
                f"INSERT INTO task_runs ({_TASK_COLUMNS}) VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        to_uuid_text(r.id),
                        to_uuid_text(r.phase_run_id),
                        r.task_key,
                        r.task_kind,
                        r.node_ref,
                        to_bool_int(r.required),
                        r.status,
                        r.current_attempt_number,
                        r.canonical_output_reference,
                        to_timestamp_text(r.started_at),
                        to_timestamp_text(r.completed_at),
                        r.error,
                        to_timestamp_text(r.created_at),
                    )
                    for r in rows
                ],
            )
            self._con.executemany(
                "INSERT INTO task_dependencies VALUES (?, ?)",
                [(to_uuid_text(t), to_uuid_text(d)) for t, d in edges],
            )

    def list_tasks(self, phase_run_id: str) -> list[TaskRunRow]:
        rows = fetch_all(
            self._con,
            f"SELECT {_TASK_SELECT} FROM {_TASK_FROM} "
            "WHERE t.phase_run_id = ? ORDER BY t.task_key",
            (to_uuid_text(phase_run_id),),
        )
        return [_to_task(r) for r in rows]

    def get_task(self, task_run_id: str) -> TaskRunRow | None:
        row = fetch_one(
            self._con,
            f"SELECT {_TASK_SELECT} FROM {_TASK_FROM} WHERE t.id = ?",
            (to_uuid_text(task_run_id),),
        )
        return None if row is None else _to_task(row)

    def list_dependencies(self, phase_run_id: str) -> list[tuple[str, str]]:
        rows = fetch_all(
            self._con,
            "SELECT d.task_run_id, d.depends_on_task_run_id FROM task_dependencies d "
            "JOIN task_runs t ON t.id = d.task_run_id WHERE t.phase_run_id = ?",
            (to_uuid_text(phase_run_id),),
        )
        return [(r["task_run_id"], r["depends_on_task_run_id"]) for r in rows]

    def promote_ready_tasks(self, phase_run_id: str) -> list[str]:
        """Promote tasks whose dependencies have all succeeded.

        Computed from the persisted edges, in SQL, so recovery and steady-state
        dispatch use the same rule. A task with a failed or skipped dependency
        is not promoted — it is skipped by the caller, which knows whether the
        dependency was required.
        """

        with atomic(self._con):
            rows = fetch_all(
                self._con,
                "SELECT t.id FROM task_runs t WHERE t.phase_run_id = ? "
                "AND t.status IN ('pending', 'blocked') AND NOT EXISTS ("
                "  SELECT 1 FROM task_dependencies d JOIN task_runs u "
                "    ON u.id = d.depends_on_task_run_id "
                "  WHERE d.task_run_id = t.id AND u.status <> 'succeeded'"
                ")",
                (to_uuid_text(phase_run_id),),
            )
            ids = [r["id"] for r in rows]
            if ids:
                self._con.executemany(
                    "UPDATE task_runs SET status = 'ready' WHERE id = ? "
                    "AND status IN ('pending', 'blocked')",
                    [(i,) for i in ids],
                )
            return ids

    def claim_task(
        self,
        task_run_id: str,
        *,
        attempt_id: str,
        token: str,
        boot_id: str,
        now: datetime,
    ) -> int | None:
        with atomic(self._con):
            matched = execute(
                self._con,
                "UPDATE task_runs SET status = 'running', started_at = ?, "
                "current_attempt_number = current_attempt_number + 1 "
                "WHERE id = ? AND status = 'ready'",
                (to_timestamp_text(now), to_uuid_text(task_run_id)),
            )
            if matched != 1:
                return None
            row = fetch_one(
                self._con,
                "SELECT current_attempt_number AS n FROM task_runs WHERE id = ?",
                (to_uuid_text(task_run_id),),
            )
            number = int(row["n"]) if row is not None else 0
            self._con.execute(
                f"INSERT INTO task_attempts ({_ATTEMPT_COLUMNS}) VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    to_uuid_text(attempt_id),
                    to_uuid_text(task_run_id),
                    number,
                    token,
                    boot_id,
                    None,
                    "starting",
                    to_timestamp_text(now),
                    None,
                    None,
                    None,
                ),
            )
            return number

    def complete_task(
        self,
        task_run_id: str,
        *,
        status: TaskStatus,
        token: str,
        now: datetime,
        canonical_output_reference: str | None = None,
        error: str | None = None,
        performance_json: TaskPerformanceMetrics | None = None,
    ) -> bool:
        attempt_status: AttemptStatus = (
            "succeeded" if status == "succeeded" else "failed"
        )
        with atomic(self._con):
            # The token check is the fence. A delayed completion from a
            # superseded attempt must not overwrite current state, and matching
            # on attempt_number alone would let a retry's late reply land on the
            # retry that replaced it. The terminal-status check makes terminal
            # rows immutable: a relaunch re-executing an already-settled task
            # (its token still current) must not flip failed to succeeded —
            # that would silently grant exhausted retries another attempt.
            matched = execute(
                self._con,
                "UPDATE task_attempts SET status = ?, completed_at = ?, error = ? "
                "WHERE execution_token = ? AND task_run_id = ? "
                "AND attempt_number = ("
                "  SELECT current_attempt_number FROM task_runs WHERE id = ?"
                ") AND (SELECT status FROM task_runs WHERE id = ?) NOT IN "
                "('succeeded', 'failed', 'cancelled', 'skipped')",
                (
                    attempt_status,
                    to_timestamp_text(now),
                    _stored(error),
                    token,
                    to_uuid_text(task_run_id),
                    to_uuid_text(task_run_id),
                    to_uuid_text(task_run_id),
                ),
            )
            if matched != 1:
                return False
            execute(
                self._con,
                "UPDATE task_runs SET status = ?, completed_at = ?, error = ?, "
                "canonical_output_reference = COALESCE(?, canonical_output_reference) "
                "WHERE id = ?",
                (
                    status,
                    to_timestamp_text(now),
                    _stored(error),
                    canonical_output_reference,
                    to_uuid_text(task_run_id),
                ),
            )
            if performance_json is not None:
                self._con.execute(
                    "INSERT INTO task_run_performance "
                    "(task_run_id, performance_json) VALUES (?, ?) "
                    "ON CONFLICT (task_run_id) DO UPDATE SET "
                    "performance_json = excluded.performance_json",
                    (
                        to_uuid_text(task_run_id),
                        to_json_text(performance_json.model_dump(mode="json")),
                    ),
                )
            return True

    def record_task_download(
        self, task_run_id: str, *, bytes_done: int, bytes_total: int | None
    ) -> None:
        with atomic(self._con):
            self._con.execute(
                "INSERT INTO task_run_downloads (task_run_id, bytes_done, bytes_total) "
                "VALUES (?, ?, ?) ON CONFLICT (task_run_id) DO UPDATE SET "
                "bytes_done = excluded.bytes_done, bytes_total = excluded.bytes_total",
                (to_uuid_text(task_run_id), bytes_done, bytes_total),
            )

    def settle_unstarted_task(
        self, task_run_id: str, *, status: TaskStatus, now: datetime, error: str | None
    ) -> bool:
        # `current_attempt_number = 0` is the whole safety property: a task that
        # has ever been claimed is untouchable here and still settles only
        # through its attempt token.
        return (
            execute(
                self._con,
                "UPDATE task_runs SET status = ?, error = ?, completed_at = ? "
                "WHERE id = ? AND current_attempt_number = 0 "
                "AND status IN ('pending', 'blocked', 'ready')",
                (
                    status,
                    _stored(error),
                    to_timestamp_text(now),
                    to_uuid_text(task_run_id),
                ),
            )
            == 1
        )

    def get_current_attempt(self, task_run_id: str) -> TaskAttemptRow | None:
        row = fetch_one(
            self._con,
            f"SELECT {_ATTEMPT_COLUMNS} FROM task_attempts a "
            "WHERE a.task_run_id = ? AND a.attempt_number = ("
            "  SELECT current_attempt_number FROM task_runs WHERE id = ?)",
            (to_uuid_text(task_run_id), to_uuid_text(task_run_id)),
        )
        return None if row is None else _to_attempt(row)

    def interrupt_attempts_from_earlier_boots(
        self, *, current_boot_id: str, now: datetime
    ) -> list[str]:
        with atomic(self._con):
            rows = fetch_all(
                self._con,
                "SELECT id, task_run_id FROM task_attempts "
                "WHERE status IN ('starting', 'running') AND process_boot_id <> ?",
                (current_boot_id,),
            )
            if not rows:
                return []
            self._con.executemany(
                "UPDATE task_attempts SET status = 'interrupted', completed_at = ? "
                "WHERE id = ?",
                [(to_timestamp_text(now), r["id"]) for r in rows],
            )
            return [r["task_run_id"] for r in rows]

    def resolve_interrupted_task(
        self, task_run_id: str, *, requeue: bool, now: datetime, error: str | None
    ) -> bool:
        status = "ready" if requeue else "failed"
        return (
            execute(
                self._con,
                "UPDATE task_runs SET status = ?, error = ?, completed_at = ? "
                "WHERE id = ? AND status = 'running'",
                (
                    status,
                    _stored(error),
                    None if requeue else to_timestamp_text(now),
                    to_uuid_text(task_run_id),
                ),
            )
            == 1
        )


class SqlitePhaseOutputRepository:
    """Publication, current-output pointers and invalidation."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    def publish(
        self, output: PhaseOutputRow, *, invalidates: list[str], now: datetime
    ) -> PhaseOutputRow:
        with atomic(self._con):
            existing = fetch_one(
                self._con,
                f"SELECT {_OUTPUT_COLUMNS} FROM phase_outputs WHERE phase_run_id = ?",
                (to_uuid_text(output.phase_run_id),),
            )
            if existing is not None:
                # Idempotent: a reconciler that finds a project marker and
                # retries this commit must not mint a second generation.
                return _to_output(existing)

            self._con.execute(
                f"INSERT INTO phase_outputs ({_OUTPUT_COLUMNS}) VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    to_uuid_text(output.id),
                    to_uuid_text(output.project_id),
                    to_uuid_text(output.scenario_id),
                    output.scenario_key,
                    output.phase_key,
                    output.phase_version,
                    output.generation,
                    to_uuid_text(output.phase_run_id),
                    output.input_fingerprint,
                    output.semantic_fingerprint,
                    to_json_text(output.upstream_output_ids_json),
                    to_json_text(output.artifact_manifest_json),
                    to_json_text(output.validation_result_json),
                    to_timestamp_text(output.created_at),
                ),
            )
            # The pointer moves to the new generation and its staleness clears:
            # this phase was just regenerated, so it is current by construction.
            self._con.execute(
                f"INSERT INTO project_phase_state ({_STATE_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?) "
                "ON CONFLICT (project_id, scenario_key, phase_key) DO UPDATE SET "
                "current_output_id = excluded.current_output_id, "
                "generation = excluded.generation, "
                "input_fingerprint = excluded.input_fingerprint, "
                "stale_since = NULL, invalidated_by_output_id = NULL, "
                "invalidation_reason = NULL, updated_at = excluded.updated_at",
                (
                    to_uuid_text(output.project_id),
                    output.scenario_key,
                    output.phase_key,
                    to_uuid_text(output.id),
                    output.generation,
                    output.input_fingerprint,
                    to_timestamp_text(now),
                ),
            )
            self._con.execute(
                "DELETE FROM workflow_phase_invalidations "
                "WHERE project_id = ? AND scenario_key = ? AND phase_key = ?",
                (
                    to_uuid_text(output.project_id),
                    output.scenario_key,
                    output.phase_key,
                ),
            )
            if invalidates:
                # Only rows that exist are touched: a descendant that never
                # published has nothing to invalidate, and inserting a stale
                # marker for it would need a current_output_id it does not have.
                self._con.executemany(
                    "UPDATE project_phase_state SET stale_since = ?, "
                    "invalidated_by_output_id = ?, "
                    # Results that were deleted stay so until computed again.
                    "invalidation_reason = CASE WHEN invalidation_reason IN "
                    "('results_deleted', 'project_reset') THEN invalidation_reason "
                    "ELSE 'upstream_generation_changed' END, "
                    "updated_at = ? "
                    "WHERE project_id = ? AND scenario_key = ? AND phase_key = ?",
                    [
                        (
                            to_timestamp_text(now),
                            to_uuid_text(output.id),
                            to_timestamp_text(now),
                            to_uuid_text(output.project_id),
                            output.scenario_key,
                            key,
                        )
                        for key in invalidates
                    ],
                )
                self._con.executemany(
                    "DELETE FROM workflow_phase_invalidations "
                    "WHERE project_id = ? AND scenario_key = ? AND phase_key = ?",
                    [
                        (
                            to_uuid_text(output.project_id),
                            output.scenario_key,
                            key,
                        )
                        for key in invalidates
                    ],
                )
            return output

    def next_generation(
        self, project_id: str, scenario_key: str, phase_key: str
    ) -> int:
        row = fetch_one(
            self._con,
            "SELECT COALESCE(MAX(generation), 0) AS g FROM phase_outputs "
            "WHERE project_id = ? AND scenario_key = ? AND phase_key = ?",
            (to_uuid_text(project_id), scenario_key, phase_key),
        )
        return (int(row["g"]) if row is not None else 0) + 1

    def get_current(
        self, project_id: str, scenario_key: str, phase_key: str
    ) -> ProjectPhaseStateRow | None:
        row = fetch_one(
            self._con,
            f"SELECT {_STATE_COLUMNS} FROM project_phase_state "
            "WHERE project_id = ? AND scenario_key = ? AND phase_key = ?",
            (to_uuid_text(project_id), scenario_key, phase_key),
        )
        return None if row is None else _to_state(row)

    def list_current(
        self, project_id: str, scenario_key: str
    ) -> list[ProjectPhaseStateRow]:
        rows = fetch_all(
            self._con,
            f"SELECT {_STATE_COLUMNS} FROM project_phase_state "
            "WHERE project_id = ? AND scenario_key = ?",
            (to_uuid_text(project_id), scenario_key),
        )
        return [_to_state(r) for r in rows]

    def invalidate_current(
        self,
        project_id: str,
        scenario_key: str,
        phase_key: str,
        *,
        now: datetime,
        reason: str = "data_removed",
        workflow_run_id: str | None = None,
    ) -> bool:
        # Only a currently-fresh pointer is stamped; a repeat call keeps the
        # original stale_since instead of sliding it forward. A reset also says so on
        # one that was stale already: what it names is gone, whatever came first. The schema
        # requires every stale row to name its invalidating output, and no
        # workflow output caused this — the data under the CURRENT output was
        # removed — so the pointer names itself and the reason says why.
        if workflow_run_id is not None and reason != "upstream_refresh_pending":
            raise ValueError("workflow_run_id is reserved for upstream_refresh_pending")
        with atomic(self._con):
            changed = execute(
                self._con,
                "UPDATE project_phase_state SET "
                "stale_since = COALESCE(stale_since, ?), "
                "invalidated_by_output_id = current_output_id, "
                "invalidation_reason = ?, updated_at = ? "
                "WHERE project_id = ? AND scenario_key = ? AND phase_key = ? "
                "AND (stale_since IS NULL OR ? = 'project_reset')",
                (
                    to_timestamp_text(now),
                    reason,
                    to_timestamp_text(now),
                    to_uuid_text(project_id),
                    scenario_key,
                    phase_key,
                    reason,
                ),
            )
            if changed and workflow_run_id is not None:
                self._con.execute(
                    "INSERT INTO workflow_phase_invalidations "
                    "(project_id, scenario_key, phase_key, workflow_run_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        to_uuid_text(project_id),
                        scenario_key,
                        phase_key,
                        to_uuid_text(workflow_run_id),
                        to_timestamp_text(now),
                    ),
                )
            return changed == 1

    def restore_workflow_invalidations(
        self, workflow_run_id: str, *, now: datetime
    ) -> int:
        """Restore same-input descendants if this run published no replacement."""

        with atomic(self._con):
            restored = execute(
                self._con,
                "UPDATE project_phase_state SET stale_since = NULL, "
                "invalidated_by_output_id = NULL, invalidation_reason = NULL, "
                "updated_at = ? WHERE invalidation_reason = "
                "'upstream_refresh_pending' AND EXISTS ("
                "SELECT 1 FROM workflow_phase_invalidations pending "
                "WHERE pending.project_id = project_phase_state.project_id "
                "AND pending.scenario_key = project_phase_state.scenario_key "
                "AND pending.phase_key = project_phase_state.phase_key "
                "AND pending.workflow_run_id = ?)",
                (to_timestamp_text(now), to_uuid_text(workflow_run_id)),
            )
            self._con.execute(
                "DELETE FROM workflow_phase_invalidations WHERE workflow_run_id = ?",
                (to_uuid_text(workflow_run_id),),
            )
            return restored

    def get_output(self, output_id: str) -> PhaseOutputRow | None:
        row = fetch_one(
            self._con,
            f"SELECT {_OUTPUT_COLUMNS} FROM phase_outputs WHERE id = ?",
            (to_uuid_text(output_id),),
        )
        return None if row is None else _to_output(row)

    def output_at(
        self, project_id: str, scenario_key: str, phase_key: str, *, at: datetime
    ) -> PhaseOutputRow | None:
        row = fetch_one(
            self._con,
            f"SELECT {_OUTPUT_COLUMNS} FROM phase_outputs WHERE project_id = ? "
            "AND scenario_key = ? AND phase_key = ? AND created_at <= ? "
            "ORDER BY generation DESC LIMIT 1",
            (to_uuid_text(project_id), scenario_key, phase_key, to_timestamp_text(at)),
        )
        return None if row is None else _to_output(row)


# --- Row mapping -----------------------------------------------------


def _to_workflow(row: Any) -> WorkflowRunRow:
    return WorkflowRunRow(
        id=row["id"],
        project_id=row["project_id"],
        scenario_id=row["scenario_id"],
        scenario_key=row["scenario_key"],
        scope=row["scope"],
        start_phase=row["start_phase"],
        target_phase=row["target_phase"],
        recompute_policy=row["recompute_policy"],
        source_update_mode=row["source_update_mode"],
        stop_after_phase=require_bool(
            row["stop_after_phase"], column="stop_after_phase"
        ),
        status=row["status"],
        config_snapshot_id=row["config_snapshot_id"],
        workflow_definition_json=from_json_text(row["workflow_definition_json"]) or {},
        workflow_definition_hash=row["workflow_definition_hash"],
        idempotency_key=row["idempotency_key"],
        request_fingerprint=row["request_fingerprint"],
        created_by=row["created_by"],
        code_version=row["code_version"],
        trace_context=row["trace_context"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
        started_at=from_timestamp_text(row["started_at"]),
        completed_at=from_timestamp_text(row["completed_at"]),
        error=row["error"],
    )


def _to_phase(row: Any) -> PhaseRunRow:
    return PhaseRunRow(
        id=row["id"],
        workflow_run_id=row["workflow_run_id"],
        phase_key=row["phase_key"],
        phase_version=int(row["phase_version"]),
        position=int(row["position"]),
        status=row["status"],
        desired_input_fingerprint=row["desired_input_fingerprint"],
        actual_input_fingerprint=row["actual_input_fingerprint"],
        generation=row["generation"],
        reused_output_id=row["reused_output_id"],
        publication_status=row["publication_status"],
        publication_attempts=int(row["publication_attempts"]),
        relaunch_attempts=int(row["relaunch_attempts"]),
        artifact_manifest_json=from_json_text(row["artifact_manifest_json"]),
        warning_count=int(row["warning_count"]),
        warning_summary_json=from_json_text(row["warning_summary_json"]),
        started_at=from_timestamp_text(row["started_at"]),
        completed_at=from_timestamp_text(row["completed_at"]),
        error=row["error"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
    )


def _to_task(row: Any) -> TaskRunRow:
    return TaskRunRow(
        id=row["id"],
        phase_run_id=row["phase_run_id"],
        task_key=row["task_key"],
        task_kind=row["task_kind"],
        node_ref=row["node_ref"],
        required=require_bool(row["required"], column="required"),
        status=row["status"],
        current_attempt_number=int(row["current_attempt_number"]),
        canonical_output_reference=row["canonical_output_reference"],
        performance_json=from_json_text(row["performance_json"]),
        download=(
            None
            if row["bytes_done"] is None
            else TaskDownload(
                bytes_done=int(row["bytes_done"]), bytes_total=row["bytes_total"]
            )
        ),
        started_at=from_timestamp_text(row["started_at"]),
        completed_at=from_timestamp_text(row["completed_at"]),
        error=row["error"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
    )


def _to_attempt(row: Any) -> TaskAttemptRow:
    return TaskAttemptRow(
        id=row["id"],
        task_run_id=row["task_run_id"],
        attempt_number=int(row["attempt_number"]),
        execution_token=row["execution_token"],
        process_boot_id=row["process_boot_id"],
        worker_pid=row["worker_pid"],
        status=row["status"],
        started_at=from_timestamp_text(row["started_at"]),
        completed_at=from_timestamp_text(row["completed_at"]),
        error=row["error"],
        diagnostics_log_uri=row["diagnostics_log_uri"],
    )


def _to_output(row: Any) -> PhaseOutputRow:
    return PhaseOutputRow(
        id=row["id"],
        project_id=row["project_id"],
        scenario_id=row["scenario_id"],
        scenario_key=row["scenario_key"],
        phase_key=row["phase_key"],
        phase_version=int(row["phase_version"]),
        generation=int(row["generation"]),
        phase_run_id=row["phase_run_id"],
        input_fingerprint=row["input_fingerprint"],
        semantic_fingerprint=row["semantic_fingerprint"],
        upstream_output_ids_json=from_json_text(row["upstream_output_ids_json"]) or [],
        artifact_manifest_json=from_json_text(row["artifact_manifest_json"]),
        validation_result_json=from_json_text(row["validation_result_json"]),
        created_at=require_timestamp(row["created_at"], column="created_at"),
    )


def _to_state(row: Any) -> ProjectPhaseStateRow:
    return ProjectPhaseStateRow(
        project_id=row["project_id"],
        scenario_key=row["scenario_key"],
        phase_key=row["phase_key"],
        current_output_id=row["current_output_id"],
        generation=int(row["generation"]),
        input_fingerprint=row["input_fingerprint"],
        stale_since=from_timestamp_text(row["stale_since"]),
        invalidated_by_output_id=row["invalidated_by_output_id"],
        invalidation_reason=row["invalidation_reason"],
        updated_at=require_timestamp(row["updated_at"], column="updated_at"),
    )


def new_id() -> str:
    """A canonical id for a new control-plane row."""

    return str(new_row_id())


__all__ = [
    "SqlitePhaseOutputRepository",
    "SqliteWorkflowRepository",
    "new_id",
]
