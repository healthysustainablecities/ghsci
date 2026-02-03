from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ghsci.api.models import OutputArtifact
from ghsci.db.conn import execute_read, execute_write

logger = logging.getLogger(__name__)


def _utcnow_naive() -> datetime:
    # DuckDB connection is configured to UTC; store naive UTC timestamps.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _json_dumps(obj: Any) -> str:
    def _default(o: Any):
        # Prefer structured dumps for Pydantic models (e.g., LayerSource) so
        # tasks.spec can be re-hydrated later by RunIndicatorRequest validation.
        if hasattr(o, "model_dump"):
            try:
                return o.model_dump(mode="json")  # type: ignore[attr-defined]
            except Exception:
                try:
                    return o.model_dump()  # type: ignore[attr-defined]
                except Exception:
                    return str(o)
        if hasattr(o, "dict"):
            try:
                return o.dict()  # type: ignore[attr-defined]
            except Exception:
                return str(o)
        return str(o)

    return json.dumps(obj, default=_default, separators=(",", ":"), sort_keys=True)


def _json_loads(s: Optional[str], default: Any) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except Exception:
        return default


@dataclass(frozen=True)
class TaskRow:
    task_id: str
    run_id: str
    indicator_id: str
    job_id: str
    cache_key: str
    depends_on: List[str]
    spec_version: int
    spec: Dict[str, Any]
    status: str
    created_at: Optional[datetime] = None
    enqueued_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    error: Optional[str] = None


@dataclass(frozen=True)
class ArtifactRow:
    artifact_id: str
    cache_key: str
    indicator_id: str
    outputs: List[OutputArtifact]
    pointer: Optional[dict] = None
    metadata: Optional[dict] = None


class RunStore:
    """DuckDB-backed store for runs/tasks/artifacts (Stage 1 DAG)."""

    # -----------------
    # Runs
    # -----------------

    def create_or_get_run(
        self,
        *,
        run_id: str,
        project_id: str,
        requested_indicator_id: str,
        run_key: str,
        allow_duplicate: bool,
        context: Dict[str, Any],
    ) -> Tuple[str, bool]:
        """
        Create run. If allow_duplicate is False and (project_id, run_key) exists, return existing run_id.

        Returns: (run_id, created)
        """
        if not allow_duplicate:
            df = execute_read(
                "SELECT run_id FROM runs WHERE project_id = ? AND run_key = ? LIMIT 1",
                (project_id, run_key),
            )
            if hasattr(df, "empty") and not df.empty:
                return str(df.iloc[0]["run_id"]), False

        now = _utcnow_naive()
        execute_write(
            """
            INSERT INTO runs (run_id, project_id, requested_indicator_id, run_key, allow_duplicate, created_at, status, error, context)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                project_id,
                requested_indicator_id,
                run_key,
                bool(allow_duplicate),
                now,
                "queued",
                None,
                _json_dumps(context),
            ),
        )
        return run_id, True

    def get_run_context(self, run_id: str) -> Dict[str, Any]:
        """Return the JSON-decoded runs.context snapshot for a run.

        This is the immutable submission-time snapshot (full UserConfig) that execution
        must rely on. No runtime config.yaml reads are permitted in execution.
        """
        df = execute_read(
            "SELECT context FROM runs WHERE run_id = ? LIMIT 1",
            (run_id,),
        )
        if hasattr(df, "empty") and df.empty:
            raise RuntimeError(f"Run not found for run_id={run_id}")
        raw = df.iloc[0].get("context") if hasattr(df, "iloc") else None
        if not raw:
            raise RuntimeError(f"Missing runs.context for run_id={run_id}")
        try:
            ctx = json.loads(raw)
        except Exception as e:
            raise RuntimeError(
                f"Invalid runs.context JSON for run_id={run_id}: {e}"
            ) from e
        if not isinstance(ctx, dict):
            raise RuntimeError(
                f"Invalid runs.context type for run_id={run_id}: {type(ctx)}"
            )
        return ctx

    # -----------------
    # Tasks
    # -----------------

    def create_task(
        self,
        *,
        task_id: str,
        run_id: str,
        indicator_id: str,
        job_id: str,
        cache_key: str,
        depends_on_task_ids: List[str],
        spec_version: int,
        spec: Dict[str, Any],
    ) -> str:
        now = _utcnow_naive()
        execute_write(
            """
            INSERT INTO tasks (
                task_id, run_id, indicator_id, job_id, cache_key, depends_on, spec_version, spec,
                status, created_at, enqueued_at, started_at, finished_at, error
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                run_id,
                indicator_id,
                job_id,
                cache_key,
                _json_dumps(depends_on_task_ids),
                int(spec_version),
                _json_dumps(spec),
                "queued",
                now,
                None,
                None,
                None,
                None,
            ),
        )
        return task_id

    def get_task_by_job_id(self, job_id: str) -> Optional[TaskRow]:
        df = execute_read(
            """
            SELECT task_id, run_id, indicator_id, job_id, cache_key, depends_on, spec_version, spec,
                   status, created_at, enqueued_at, started_at, finished_at, error
            FROM tasks
            WHERE job_id = ?
            LIMIT 1
            """,
            (job_id,),
        )
        if hasattr(df, "empty") and df.empty:
            return None

        row = df.iloc[0].to_dict() if hasattr(df, "iloc") else None
        if not row:
            return None

        return TaskRow(
            task_id=str(row["task_id"]),
            run_id=str(row["run_id"]),
            indicator_id=str(row["indicator_id"]),
            job_id=str(row["job_id"]),
            cache_key=str(row["cache_key"]),
            depends_on=_json_loads(row.get("depends_on"), default=[]),
            spec_version=int(row.get("spec_version") or 1),
            spec=_json_loads(row.get("spec"), default={}),
            status=str(row.get("status") or "queued"),
            created_at=row.get("created_at"),
            enqueued_at=row.get("enqueued_at"),
            started_at=row.get("started_at"),
            finished_at=row.get("finished_at"),
            error=row.get("error"),
        )

    def list_tasks_for_run(self, run_id: str) -> List[TaskRow]:
        """List all tasks for a run, ordered by created_at (oldest first)."""
        df = execute_read(
            """
            SELECT task_id, run_id, indicator_id, job_id, cache_key, depends_on, spec_version, spec,
                   status, created_at, enqueued_at, started_at, finished_at, error
            FROM tasks
            WHERE run_id = ?
            ORDER BY created_at ASC
            """,
            (run_id,),
        )
        if hasattr(df, "empty") and df.empty:
            return []

        out: List[TaskRow] = []
        for _, r in df.iterrows():  # type: ignore[attr-defined]
            out.append(
                TaskRow(
                    task_id=str(r["task_id"]),
                    run_id=str(r["run_id"]),
                    indicator_id=str(r["indicator_id"]),
                    job_id=str(r["job_id"]),
                    cache_key=str(r["cache_key"]),
                    depends_on=_json_loads(r.get("depends_on"), default=[]),
                    spec_version=int(r.get("spec_version") or 1),
                    spec=_json_loads(r.get("spec"), default={}),
                    status=str(r.get("status") or "queued"),
                    created_at=r.get("created_at"),
                    enqueued_at=r.get("enqueued_at"),
                    started_at=r.get("started_at"),
                    finished_at=r.get("finished_at"),
                    error=r.get("error"),
                )
            )
        return out

    def get_tasks_by_ids(self, task_ids: List[str]) -> List[TaskRow]:
        if not task_ids:
            return []
        placeholders = ", ".join(["?"] * len(task_ids))
        df = execute_read(
            f"""
            SELECT task_id, run_id, indicator_id, job_id, cache_key, depends_on, spec_version, spec,
                   status, created_at, enqueued_at, started_at, finished_at, error
            FROM tasks
            WHERE task_id IN ({placeholders})
            """,
            tuple(task_ids),
        )
        if hasattr(df, "empty") and df.empty:
            return []
        out: List[TaskRow] = []
        for _, r in df.iterrows():  # type: ignore[attr-defined]
            out.append(
                TaskRow(
                    task_id=str(r["task_id"]),
                    run_id=str(r["run_id"]),
                    indicator_id=str(r["indicator_id"]),
                    job_id=str(r["job_id"]),
                    cache_key=str(r["cache_key"]),
                    depends_on=_json_loads(r.get("depends_on"), default=[]),
                    spec_version=int(r.get("spec_version") or 1),
                    spec=_json_loads(r.get("spec"), default={}),
                    status=str(r.get("status") or "queued"),
                    created_at=r.get("created_at"),
                    enqueued_at=r.get("enqueued_at"),
                    started_at=r.get("started_at"),
                    finished_at=r.get("finished_at"),
                    error=r.get("error"),
                )
            )
        return out

    def set_task_status(
        self,
        *,
        task_id: str,
        status: str,
        started_at: Optional[datetime] = None,
        finished_at: Optional[datetime] = None,
        error: Optional[str] = None,
    ) -> None:
        execute_write(
            """
            UPDATE tasks
            SET status = ?, started_at = COALESCE(?, started_at), finished_at = COALESCE(?, finished_at), error = ?
            WHERE task_id = ?
            """,
            (status, started_at, finished_at, error, task_id),
        )

    def set_task_status_from_job(
        self,
        *,
        job_id: str,
        status: str,
        started_at: Optional[datetime] = None,
        finished_at: Optional[datetime] = None,
        error: Optional[str] = None,
    ) -> None:
        """Synchronize task state from job state changes (jobs remain the source of truth)."""
        execute_write(
            """
            UPDATE tasks
            SET status = ?, started_at = COALESCE(?, started_at), finished_at = COALESCE(?, finished_at), error = ?
            WHERE job_id = ?
            """,
            (status, started_at, finished_at, error, job_id),
        )

    def list_candidate_queued_tasks(self, *, limit: int) -> List[TaskRow]:
        df = execute_read(
            """
            SELECT task_id, run_id, indicator_id, job_id, cache_key, depends_on, spec_version, spec,
                   status, created_at, enqueued_at, started_at, finished_at, error
            FROM tasks
            WHERE status = 'queued'
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (int(limit),),
        )
        if hasattr(df, "empty") and df.empty:
            return []

        out: List[TaskRow] = []
        for _, r in df.iterrows():  # type: ignore[attr-defined]
            out.append(
                TaskRow(
                    task_id=str(r["task_id"]),
                    run_id=str(r["run_id"]),
                    indicator_id=str(r["indicator_id"]),
                    job_id=str(r["job_id"]),
                    cache_key=str(r["cache_key"]),
                    depends_on=_json_loads(r.get("depends_on"), default=[]),
                    spec_version=int(r.get("spec_version") or 1),
                    spec=_json_loads(r.get("spec"), default={}),
                    status=str(r.get("status") or "queued"),
                    created_at=r.get("created_at"),
                    enqueued_at=r.get("enqueued_at"),
                    started_at=r.get("started_at"),
                    finished_at=r.get("finished_at"),
                    error=r.get("error"),
                )
            )
        return out

    def list_tasks_by_statuses(
        self, *, statuses: List[str], limit: int
    ) -> List[TaskRow]:
        if not statuses:
            return []
        placeholders = ", ".join(["?"] * len(statuses))
        df = execute_read(
            f"""
            SELECT task_id, run_id, indicator_id, job_id, cache_key, depends_on, spec_version, spec,
                   status, created_at, enqueued_at, started_at, finished_at, error
            FROM tasks
            WHERE status IN ({placeholders})
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (*statuses, int(limit)),
        )
        if hasattr(df, "empty") and df.empty:
            return []

        out: List[TaskRow] = []
        for _, r in df.iterrows():  # type: ignore[attr-defined]
            out.append(
                TaskRow(
                    task_id=str(r["task_id"]),
                    run_id=str(r["run_id"]),
                    indicator_id=str(r["indicator_id"]),
                    job_id=str(r["job_id"]),
                    cache_key=str(r["cache_key"]),
                    depends_on=_json_loads(r.get("depends_on"), default=[]),
                    spec_version=int(r.get("spec_version") or 1),
                    spec=_json_loads(r.get("spec"), default={}),
                    status=str(r.get("status") or "queued"),
                    created_at=r.get("created_at"),
                    enqueued_at=r.get("enqueued_at"),
                    started_at=r.get("started_at"),
                    finished_at=r.get("finished_at"),
                    error=r.get("error"),
                )
            )
        return out

    def get_task_statuses(self, task_ids: Iterable[str]) -> Dict[str, str]:
        ids = list(task_ids)
        if not ids:
            return {}
        placeholders = ", ".join(["?"] * len(ids))
        df = execute_read(
            f"SELECT task_id, status FROM tasks WHERE task_id IN ({placeholders})",
            tuple(ids),
        )
        if hasattr(df, "empty") and df.empty:
            return {}
        return {str(r["task_id"]): str(r["status"]) for _, r in df.iterrows()}  # type: ignore[attr-defined]

    def claim_tasks(self, task_ids: List[str]) -> List[str]:
        """Atomically mark tasks enqueued if still queued. Returns claimed task_ids."""
        if not task_ids:
            return []
        now = _utcnow_naive()
        placeholders = ", ".join(["?"] * len(task_ids))
        params: Tuple[Any, ...] = (now, *task_ids)
        execute_write(
            f"""
            UPDATE tasks
            SET status = 'enqueued', enqueued_at = ?
            WHERE status = 'queued' AND task_id IN ({placeholders})
            """,
            params,
        )
        df = execute_read(
            f"SELECT task_id FROM tasks WHERE task_id IN ({placeholders}) AND status = 'enqueued'",
            tuple(task_ids),
        )
        if hasattr(df, "empty") and df.empty:
            return []
        return [str(r["task_id"]) for _, r in df.iterrows()]  # type: ignore[attr-defined]

    def mark_blocked_failed(self, *, task_id: str, error: str) -> None:
        now = _utcnow_naive()
        execute_write(
            """
            UPDATE tasks
            SET status = 'blocked_failed', finished_at = COALESCE(finished_at, ?), error = ?
            WHERE task_id = ? AND status IN ('queued', 'enqueued')
            """,
            (now, error, task_id),
        )

    # -----------------
    # Artifacts
    # -----------------

    def get_artifact(self, cache_key: str) -> Optional[ArtifactRow]:
        df = execute_read(
            """
            SELECT artifact_id, cache_key, indicator_id, outputs, pointer, metadata
            FROM artifacts
            WHERE cache_key = ?
            LIMIT 1
            """,
            (cache_key,),
        )
        if hasattr(df, "empty") and df.empty:
            return None
        row = df.iloc[0].to_dict()
        outputs_raw = _json_loads(row.get("outputs"), default=[])
        outputs: List[OutputArtifact] = []
        if isinstance(outputs_raw, list):
            for item in outputs_raw:
                try:
                    outputs.append(OutputArtifact.model_validate(item))
                except Exception:
                    continue
        elif isinstance(outputs_raw, dict):
            # Legacy artifact outputs stored as {format: path}
            try:
                from ghsci.spatial.indicators.registry import get_indicator_schema

                kind = get_indicator_schema(
                    str(row.get("indicator_id") or "")
                ).output_type
            except Exception:
                kind = None
            for fmt, p in outputs_raw.items():
                if not p or kind is None:
                    continue
                try:
                    ext = str(Path(str(p)).suffix.lstrip(".") or "unknown")
                except Exception:
                    ext = "unknown"
                try:
                    outputs.append(
                        OutputArtifact(
                            kind=kind,
                            format=str(fmt),
                            ext=ext,
                            path=str(p),
                            mime=None,
                            metadata={},
                        )
                    )
                except Exception:
                    continue
        return ArtifactRow(
            artifact_id=str(row["artifact_id"]),
            cache_key=str(row["cache_key"]),
            indicator_id=str(row["indicator_id"]),
            outputs=outputs,
            pointer=_json_loads(row.get("pointer"), default=None),
            metadata=_json_loads(row.get("metadata"), default=None),
        )

    def record_artifact(
        self,
        *,
        artifact_id: str,
        cache_key: str,
        indicator_id: str,
        outputs: List[OutputArtifact],
        pointer: Optional[dict] = None,
        metadata: Optional[dict] = None,
    ) -> None:
        """
        Insert artifact. If UNIQUE(cache_key) conflict occurs, caller should treat it as reuse.
        (DuckDB doesn't support INSERT..ON CONFLICT in all versions; handle via try/except at callsite.)
        """
        now = _utcnow_naive()
        execute_write(
            """
            INSERT INTO artifacts (artifact_id, cache_key, indicator_id, created_at, outputs, pointer, metadata)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                artifact_id,
                cache_key,
                indicator_id,
                now,
                _json_dumps(outputs),
                _json_dumps(pointer) if pointer is not None else None,
                _json_dumps(metadata) if metadata is not None else None,
            ),
        )

    def update_artifact_by_cache_key(
        self,
        *,
        cache_key: str,
        outputs: List[OutputArtifact],
        pointer: Optional[dict] = None,
        metadata: Optional[dict] = None,
    ) -> None:
        """Update an existing artifact record by cache_key (best-effort)."""
        execute_write(
            """
            UPDATE artifacts
            SET outputs = ?, pointer = ?, metadata = ?
            WHERE cache_key = ?
            """,
            (
                _json_dumps(outputs),
                _json_dumps(pointer) if pointer is not None else None,
                _json_dumps(metadata) if metadata is not None else None,
                cache_key,
            ),
        )
