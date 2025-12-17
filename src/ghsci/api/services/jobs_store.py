import json
import logging
import os
from datetime import timezone
from typing import Dict, List, Optional

from ghsci.api.models import JobResponse
from ghsci.api.utils.datetime_utils import as_aware_utc, to_naive_utc
from ghsci.api.utils.serialization import ensure_jsonable
from ghsci.db.conn import execute_read, execute_write, execute_write_multi
from ghsci.settings.loader import get_active_project

logger = logging.getLogger(__name__)


class JobStore:
    """Store for managing jobs in the database."""

    TABLE_NAME = "jobs"

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Context manager - no cleanup needed as DatabaseManager handles connections."""
        return False  # Re-raise exceptions if any

    async def create_job(self, job: JobResponse) -> JobResponse:
        """Create a new job with validation."""
        # Debug logging
        logger.info(f"Creating job in database: {job.id}")
        logger.debug(
            f"Job details - indicator_id: {job.indicator_id}, status: {job.status}"
        )

        # Validate that project_id is provided
        if not job.project_id:
            raise ValueError("Cannot create job: project_id is required")

        # VALIDATION: Ensure new jobs have proper initial state
        if job.status != "queued":
            raise ValueError(
                f"New job {job.id} must have status 'queued', got '{job.status}'"
            )
        if job.startedAt is not None:
            raise ValueError(f"New job {job.id} cannot have startedAt timestamp")
        if job.finishedAt is not None:
            raise ValueError(f"New job {job.id} cannot have finishedAt timestamp")

        # Check if job already exists by ID (prevents constraint violation)
        existing_by_id = await self.get_job(job.id)
        if existing_by_id:
            logger.info(f"Job {job.id} already exists, returning existing job")
            return existing_by_id

        # Deduplication by param_hash is handled at the route/service level based on allow_duplicate.
        # Storage layer should not apply unconditional deduplication.

        sql = f"""
        INSERT INTO {self.TABLE_NAME} (
            id, indicator_id, param_hash, status, project_id, created_at, started_at, finished_at, error, outputs, progress, context
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        # Ensure no Path objects anywhere in job data before database save
        safe_outputs = ensure_jsonable(job.outputs)
        safe_context = ensure_jsonable(job.context) if job.context is not None else None

        try:
            # Log DB connection info
            try:
                from ghsci.db.conn import db_manager
                from ghsci.settings.core_config import get_db_url

                db_url = get_db_url()
                conn = db_manager.get_connection()
                logger.info(
                    f"[JobStore.create_job] INSERT job_id={job.id} project_id={job.project_id} db_url={db_url} conn_id={id(conn)}"
                )
                # Extra diagnostics: database list
                try:
                    dbs = execute_read("PRAGMA database_list")
                    dbg = (
                        dbs.to_dict(orient="records")
                        if hasattr(dbs, "to_dict")
                        else str(dbs)
                    )
                    logger.debug(f"[JobStore.create_job] PRAGMA database_list: {dbg}")
                except Exception as pe:
                    logger.debug(
                        f"[JobStore.create_job] PRAGMA database_list failed: {pe}"
                    )
                # Confirm table existence and columns
                try:
                    tbl_df = execute_read(
                        "SELECT COUNT(*) AS cnt FROM information_schema.tables WHERE table_name = 'jobs'"
                    )
                    tbl_cnt = int(tbl_df.iloc[0]["cnt"]) if not tbl_df.empty else 0
                    logger.debug(
                        f"[JobStore.create_job] table 'jobs' exists: {tbl_cnt == 1}"
                    )
                    if tbl_cnt == 1:
                        cols_df = execute_read(
                            "SELECT column_name FROM information_schema.columns WHERE table_name = 'jobs' ORDER BY ordinal_position"
                        )
                        cols = list(cols_df["column_name"]) if not cols_df.empty else []
                        logger.debug(f"[JobStore.create_job] jobs columns: {cols}")
                except Exception as ce:
                    logger.debug(
                        f"[JobStore.create_job] schema introspection failed: {ce}"
                    )
                # Pre-insert count for this id
                try:
                    pre_df = execute_read(
                        f"SELECT COUNT(*) AS cnt FROM {self.TABLE_NAME} WHERE id = ?",
                        (job.id,),
                    )
                    pre_cnt = int(pre_df.iloc[0]["cnt"]) if not pre_df.empty else 0
                    logger.debug(
                        f"[JobStore.create_job] PRE-INSERT count(id={job.id})={pre_cnt}"
                    )
                except Exception as pce:
                    logger.debug(
                        f"[JobStore.create_job] PRE-INSERT count failed for id={job.id}: {pce}"
                    )
            except Exception:
                pass

            execute_write(
                sql,
                (
                    job.id,
                    job.indicator_id,
                    job.param_hash,
                    job.status,
                    job.project_id,
                    to_naive_utc(job.createdAt),
                    to_naive_utc(job.startedAt),
                    to_naive_utc(job.finishedAt),
                    job.error,
                    json.dumps(safe_outputs),
                    job.progress,
                    json.dumps(safe_context) if safe_context is not None else None,
                ),
            )

            # Read-after-write verification on the same connection
            try:
                verify_df = execute_read(
                    f"SELECT COUNT(*) AS cnt FROM {self.TABLE_NAME} WHERE id = ?",
                    (job.id,),
                )
                cnt = int(verify_df.iloc[0]["cnt"]) if not verify_df.empty else 0
                if cnt == 1:
                    logger.info(
                        f"[JobStore.create_job] VERIFY INSERT OK job_id={job.id} count={cnt}"
                    )
                else:
                    logger.warning(
                        f"[JobStore.create_job] VERIFY INSERT MISSING job_id={job.id} count={cnt}"
                    )
            except Exception as ve:
                logger.error(
                    f"[JobStore.create_job] VERIFY INSERT FAILED job_id={job.id}: {ve}"
                )
        except Exception as e:
            # Handle duplicate key constraint violations (race condition safety net)
            error_msg = str(e).lower()
            # Log error with SQL/param preview and connection
            try:
                from ghsci.db.conn import db_manager
                from ghsci.settings.core_config import get_db_url

                db_url = get_db_url()
                conn = db_manager.get_connection()
            except Exception:
                db_url = "<unknown>"
                conn = None
            try:
                params_preview = (
                    job.id,
                    job.indicator_id,
                    job.param_hash,
                    job.status,
                    job.project_id,
                    str(to_naive_utc(job.createdAt)),
                    str(to_naive_utc(job.startedAt)),
                    str(to_naive_utc(job.finishedAt)),
                    (
                        (job.error[:120] + "...")
                        if isinstance(job.error, str) and len(job.error) > 120
                        else job.error
                    ),
                    f"json({len(json.dumps(safe_outputs))} chars)",
                    job.progress,
                )
            except Exception:
                params_preview = ("<unavailable>",)
            logger.error(
                f"[JobStore.create_job] INSERT ERROR job_id={job.id} db_url={db_url} conn_id={id(conn) if conn else '<none>'} error={e} sql_head={sql.strip().splitlines()[0][:80]} params_preview={params_preview}",
                exc_info=True,
            )
            if any(
                keyword in error_msg
                for keyword in ["constraint", "duplicate", "primary key", "unique"]
            ):
                logger.warning(
                    f"Duplicate key constraint violation for job {job.id}, attempting to return existing job"
                )
                # Try to retrieve existing job by ID (idempotent behavior)
                # Use a small retry loop in case of timing issues
                import asyncio

                for attempt in range(3):
                    existing_job = await self.get_job(job.id)
                    if existing_job:
                        logger.info(
                            f"Returning existing job {job.id} due to duplicate key constraint (attempt {attempt + 1})"
                        )
                        return existing_job
                    # Brief delay before retry (exponential backoff)
                    if attempt < 2:
                        await asyncio.sleep(0.01 * (2**attempt))

                # If we still can't find it, check if maybe another concurrent request succeeded
                # by checking param_hash instead
                try:
                    existing_by_hash = await self.get_job_by_param_hash(job.param_hash)
                    if existing_by_hash and existing_by_hash.id == job.id:
                        logger.info(
                            f"Found existing job {job.id} by param_hash after constraint violation"
                        )
                        return existing_by_hash
                except Exception as hash_err:
                    logger.debug(f"Failed to check by param_hash: {hash_err}")

                # This shouldn't happen with uuid4, but protects against bugs
                logger.error(
                    f"Duplicate key error for job {job.id} but job not found in database after retries. "
                    f"Error: {e}"
                )
                raise ValueError(
                    f"Failed to create job {job.id}: duplicate key constraint violation. "
                    f"This may indicate a race condition or bug in job ID generation. "
                    f"Original error: {str(e)}"
                ) from e
            # Re-raise other exceptions as-is
            raise

        # Debug logging
        logger.info(f"Job successfully created in database: {job.id}")
        return job

    async def update_job(self, job: JobResponse):
        """Update job with validation for timestamp consistency."""
        # VALIDATION: Ensure timestamp consistency for completed jobs
        if job.status in ["completed", "failed", "cancelled"]:
            if job.startedAt is None:
                raise ValueError(
                    f"Job {job.id} cannot be {job.status} without startedAt timestamp"
                )
            if job.finishedAt is None:
                raise ValueError(
                    f"Job {job.id} cannot be {job.status} without finishedAt timestamp"
                )

        # VALIDATION: Ensure timestamp ordering consistency
        if job.startedAt is not None and job.finishedAt is not None:
            try:
                # Convert both timestamps to UTC for comparison
                started_utc = (
                    job.startedAt.astimezone(timezone.utc)
                    if job.startedAt.tzinfo
                    else job.startedAt.replace(tzinfo=timezone.utc)
                )
                finished_utc = (
                    job.finishedAt.astimezone(timezone.utc)
                    if job.finishedAt.tzinfo
                    else job.finishedAt.replace(tzinfo=timezone.utc)
                )

                if started_utc > finished_utc:
                    raise ValueError(
                        f"Job {job.id} startedAt ({job.startedAt}) cannot be after finishedAt ({job.finishedAt})"
                    )
            except TypeError:
                # Skip comparison if timestamps are not comparable (e.g., timezone-aware vs naive)
                pass

        # VALIDATION: Ensure running jobs have startedAt but not finishedAt
        elif job.status == "running":
            if job.startedAt is None:
                raise ValueError(
                    f"Job {job.id} cannot be running without startedAt timestamp"
                )
            if job.finishedAt is not None:
                raise ValueError(
                    f"Job {job.id} cannot be running with finishedAt timestamp"
                )

        sql = f"""
        UPDATE {self.TABLE_NAME} SET
            indicator_id=?, status=?, started_at=?, finished_at=?, error=?, outputs=?, progress=?
        WHERE id=?
        """
        # Ensure no Path objects anywhere in job data before database save
        safe_outputs = ensure_jsonable(job.outputs)

        execute_write(
            sql,
            (
                job.indicator_id,
                job.status,
                to_naive_utc(job.startedAt),
                to_naive_utc(job.finishedAt),
                job.error,
                json.dumps(safe_outputs),
                job.progress,
                job.id,
            ),
        )
        # No event publishing here. StepManager is the single source of status/progress events.

    async def get_job(self, job_id: str) -> Optional[JobResponse]:
        """Get job by ID."""
        try:
            sql = f"SELECT * FROM {self.TABLE_NAME} WHERE id = ?"
            result = execute_read(sql, (job_id,))

            if result.empty:
                return None

            row = result.iloc[0]
            return self._row_to_job(row)

        except Exception as e:
            logger.error(f"Failed to get job {job_id}: {e}")
            raise

    async def get_job_by_param_hash(self, param_hash: str) -> Optional[JobResponse]:
        """Get job by param_hash."""
        try:
            sql = f"SELECT * FROM {self.TABLE_NAME} WHERE param_hash = ?"
            result = execute_read(sql, (param_hash,))

            if result.empty:
                return None

            row = result.iloc[0]
            return self._row_to_job(row)

        except Exception as e:
            logger.error(f"Failed to get job by param_hash {param_hash}: {e}")
            raise

    async def get_job_by_hash(
        self, project_id: str, indicator_id: str, param_hash: str
    ) -> Optional[JobResponse]:
        """Get the best matching job for (project_id, indicator_id, param_hash).

        Preference order:
        1) Terminal statuses (completed/failed/cancelled) by newest created_at
        2) Otherwise newest active (queued/running)
        """
        try:
            sql = f"""
            SELECT * FROM {self.TABLE_NAME}
            WHERE project_id = ? AND indicator_id = ? AND param_hash = ?
            ORDER BY
              CASE WHEN status IN ('completed','failed','cancelled') THEN 1 ELSE 0 END DESC,
              created_at DESC
            LIMIT 1
            """
            result = execute_read(sql, (project_id, indicator_id, param_hash))

            if result.empty:
                return None

            row = result.iloc[0]
            return self._row_to_job(row)

        except Exception as e:
            logger.error(
                f"Failed to get job by hash (project_id={project_id}, indicator_id={indicator_id}): {e}"
            )
            raise

    async def list_jobs(
        self,
        status: Optional[str] = None,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
    ) -> List[JobResponse]:
        """List jobs with optional status filtering and pagination, filtered by active project.

        Args:
            status: Single status to filter by (optional). Use 'active' for running/queued jobs.
            limit: Maximum number of jobs to return (optional).
            offset: Number of jobs to skip (optional, default 0).

        Returns:
            List[JobResponse]: List of jobs, or slice if pagination provided.
        """
        try:
            project_id = get_active_project()

            if project_id:
                sql = f"SELECT * FROM {self.TABLE_NAME} WHERE project_id = ?"
                params = [project_id]

                if status:
                    if status == "active":
                        # Special case: active means running or queued
                        sql += " AND status IN (?,?)"
                        params.extend(["running", "queued"])
                    else:
                        sql += " AND status = ?"
                        params.append(status)

                sql += " ORDER BY created_at DESC"
            else:
                return []

            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                params.extend([limit, offset or 0])

            result = execute_read(sql, tuple(params))
            return [self._row_to_job(result.iloc[i]) for i in range(len(result))]

        except Exception as e:
            logger.error(f"Failed to list jobs: {e}")
            raise

    async def get_status_counts(self) -> Dict[str, int]:
        """Return counts of jobs grouped by status for the active project."""
        try:
            project_id = get_active_project()
            if not project_id:
                return {}

            sql = f"""
            SELECT status, COUNT(*) as count
            FROM {self.TABLE_NAME}
            WHERE project_id = ?
            GROUP BY status
            """
            result = execute_read(sql, (project_id,))
            counts: Dict[str, int] = {}
            for _, row in result.iterrows():
                counts[str(row["status"])] = int(row["count"])
            return counts
        except Exception as e:
            logger.error(f"Failed to aggregate job status counts: {e}")
            raise

    async def delete_all_jobs(self) -> int:
        """Delete all jobs for the active project.

        Returns:
            int: Number of jobs deleted.
        """
        try:
            project_id = get_active_project()
            if not project_id:
                return 0

            # Get all jobs for this project to clean up log files
            jobs_to_delete = await self.list_jobs()
            deleted_count = len(jobs_to_delete)

            # Delete log files + job output dirs (best-effort) using canonical resolver
            for job in jobs_to_delete:
                try:
                    from ghsci.api.services.run_store import RunStore
                    from ghsci.utils.paths import compute_job_paths

                    ctx = getattr(job, "context", None) or {}
                    if not isinstance(ctx, dict):
                        continue
                    run_id = str(ctx.get("run_id") or "").strip()
                    if not run_id:
                        continue
                    run_ctx = RunStore().get_run_context(run_id)
                    paths = compute_job_paths(
                        run_context=run_ctx,
                        indicator_id=getattr(job, "indicator_id", ""),
                        job_id=getattr(job, "id", ""),
                    )
                    try:
                        if paths.log_path and os.path.exists(paths.log_path):
                            os.remove(paths.log_path)
                    except OSError as e:
                        logger.warning(
                            f"Could not remove log file {paths.log_path}: {e}"
                        )
                    try:
                        if paths.job_dir and os.path.exists(paths.job_dir):
                            import shutil

                            shutil.rmtree(paths.job_dir, ignore_errors=True)
                    except Exception as e:
                        logger.warning(f"Could not remove job dir {paths.job_dir}: {e}")
                except Exception as log_error:
                    logger.warning(
                        f"Error handling log deletion for job {job.id}: {log_error}"
                    )

            # Delete all jobs from database
            sql = f"DELETE FROM {self.TABLE_NAME} WHERE project_id = ?"
            execute_write(sql, (project_id,))

            logger.info(f"Deleted {deleted_count} jobs for project {project_id}")
            return deleted_count

        except Exception as e:
            logger.error(f"Failed to delete all jobs: {e}")
            raise

    async def truncate_jobs_table(self) -> int:
        """Delete ALL jobs and ALL job_logs rows (global wipe).

        This is intended as a maintenance operation when the job schema changes
        (e.g., outputs shape changes). It does not require an active project.
        """
        try:
            # Count first for reporting (best-effort)
            try:
                df = execute_read(f"SELECT COUNT(*) AS cnt FROM {self.TABLE_NAME}")
                count = (
                    int(df.iloc[0]["cnt"])
                    if hasattr(df, "iloc") and not df.empty
                    else 0
                )
            except Exception:
                count = 0

            execute_write_multi(
                [
                    ("DELETE FROM job_logs", ()),
                    (f"DELETE FROM {self.TABLE_NAME}", ()),
                ]
            )
            logger.info("Truncated jobs table (deleted %s rows)", count)
            return count
        except Exception as e:
            logger.error("Failed to truncate jobs table: %s", e)
            raise

    async def delete_job(self, job_id: str):
        """Delete job and associated job_logs entries in a single transaction."""
        try:
            # Delete job_logs first, then job - both in one transaction
            execute_write_multi(
                [
                    (f"DELETE FROM job_logs WHERE job_id = ?", (job_id,)),
                    (f"DELETE FROM {self.TABLE_NAME} WHERE id = ?", (job_id,)),
                ]
            )

        except Exception as e:
            logger.error(f"Failed to delete job {job_id}: {e}")
            raise

    def _row_to_job(self, row) -> JobResponse:
        """Convert database row to JobResponse model."""

        def convert_value(value):
            """Convert pandas types to Python types."""
            from datetime import datetime, timezone

            import numpy as np
            import pandas as pd

            # Handle pandas NaT (Not a Time)
            if pd.isna(value):
                return None

            # Handle pandas Timestamp
            if hasattr(value, "to_pydatetime"):
                dt = value.to_pydatetime()
                return as_aware_utc(dt)

            # Handle numpy types
            if isinstance(value, np.floating):
                return float(value)
            if isinstance(value, np.integer):
                return int(value)

            # Handle UUID objects (convert to string)
            if hasattr(value, "__class__") and value.__class__.__name__ == "UUID":
                return str(value)

            # Return as-is for other types (str, None, etc.)
            return value

        try:
            context_data = None
            if "context" in row.index:
                raw_context = row["context"]
                context_data = json.loads(raw_context) if raw_context else None

            job = JobResponse(
                id=row["id"],
                indicator_id=row["indicator_id"],
                param_hash=row["param_hash"],
                status=row["status"],
                project_id=convert_value(row.get("project_id")),
                createdAt=convert_value(row["created_at"]),
                startedAt=convert_value(row["started_at"]),
                finishedAt=convert_value(row["finished_at"]),
                error=row["error"],
                outputs=json.loads(row["outputs"]) if row["outputs"] else [],
                progress=convert_value(row["progress"]),
                context=context_data,
            )
            return job
        except Exception as e:
            logger.debug(f"Exception in _row_to_job: {type(e).__name__}: {e}")
            import traceback

            logger.debug(traceback.format_exc())
            raise
