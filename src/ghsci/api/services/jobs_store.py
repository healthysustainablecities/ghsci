import json
import logging
from datetime import datetime, timezone
from typing import List, Optional

from ghsci.api.models import JobEvent, JobResponse

logger = logging.getLogger(__name__)
from ghsci.api.services.event_bus import event_bus
from ghsci.settings import settings
from ghsci.settings.loader import get_active_project
from ghsci.spatial.storage.connection_manager import (
    configure_connection,
    execute,
    execute_write,
)


class JobStore:
    def __init__(self):
        # Configure the connection using the connection manager
        configure_connection(
            "jobs",
            db_url=str(settings.core.db_jobs_url),
            max_memory="2GB",
            threads=2,
            auto_load_spatial=True,
        )

        # CRITICAL FIX: Set DuckDB timezone to UTC to avoid timezone confusion
        try:
            execute("SET TimeZone='UTC'", name="jobs")
        except Exception as e:
            print(f"WARNING: Could not set DuckDB timezone to UTC: {e}")
        self.table = "jobs"

    async def _ensure_connection_healthy(self):
        """Check if database connection is available and healthy."""
        try:
            # Simple health check - try to execute a lightweight query
            result = execute("SELECT 1", name="jobs", fetchdf=True)
            # Connection is healthy - no need to log every time
            pass
            return True
        except Exception as e:
            import os

            print(
                f"ERROR: Database connection health check failed for jobs. URL: {settings.core.db_jobs_url}. Error: {e}"
            )
            if "lock" in str(e).lower():
                print(
                    f"DEBUG: Potential lock holder PID from error: extract if possible, e.g., via lsof or ps"
                )
            return False

    def _ensure_no_paths(self, obj):
        """Recursively convert any Path objects to strings to avoid DuckDB errors."""
        if isinstance(obj, dict):
            return {k: self._ensure_no_paths(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [self._ensure_no_paths(item) for item in obj]
        elif hasattr(
            obj, "__fspath__"
        ):  # Check if it's a path-like object (Path, str, etc.)
            return str(obj)
        else:
            return obj

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """GUARANTEED cleanup - always called even on exceptions."""
        try:
            # Force cleanup any active connections
            if hasattr(self, "_active_connection"):
                self._active_connection.close()
                self._active_connection = None
        except Exception as cleanup_error:
            # Log cleanup errors but don't suppress the original exception
            print(f"ERROR: Error during connection cleanup: {cleanup_error}")

        # Always re-raise the original exception if there was one
        if exc_type is not None:
            return False  # Re-raise the exception
        return True

    async def create_job(self, job: JobResponse) -> JobResponse:
        """Create a new job with validation."""
        # Debug logging
        logger.info(f"💾 Creating job in database: {job.id}")
        logger.info(
            f"📊 Job details - indicator_id: {job.indicator_id}, status: {job.status}"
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

        # 🔄 TEMPORARILY DISABLED: Duplicate job prevention in JobStore
        # TODO: Re-enable duplicate prevention by uncommenting the next 2 lines when needed
        # existing_job = await self.get_job_by_param_hash(job.param_hash)
        # if existing_job:
        #     return existing_job
        sql = f"""
        INSERT INTO {self.table} (
            id, indicator_id, param_hash, status, project_id, created_at, started_at, finished_at, error, outputs, progress, modified_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        # Ensure no Path objects anywhere in job data before database save
        safe_outputs = self._ensure_no_paths(job.outputs)

        # Convert timezone-aware timestamps to naive UTC for DuckDB storage
        def to_naive_utc(dt):
            if dt is None:
                return None
            if dt.tzinfo is not None:
                return dt.astimezone(timezone.utc).replace(tzinfo=None)
            return dt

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
                to_naive_utc(job.modifiedAt),
            ),
            name="jobs",
        )

        # Debug logging
        logger.info(f"✅ Job successfully created in database: {job.id}")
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

        # VALIDATION: Ensure timestamp consistency for completed jobs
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
        UPDATE {self.table} SET
            indicator_id=?, status=?, started_at=?, finished_at=?, error=?, outputs=?, progress=?, modified_at=?
        WHERE id=?
        """
        # Ensure no Path objects anywhere in job data before database save
        safe_outputs = self._ensure_no_paths(job.outputs)

        # Convert timezone-aware timestamps to naive UTC for DuckDB storage
        def to_naive_utc(dt):
            if dt is None:
                return None
            if dt.tzinfo is not None:
                return dt.astimezone(timezone.utc).replace(tzinfo=None)
            return dt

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
                to_naive_utc(job.modifiedAt),
                job.id,
            ),
            name="jobs",
        )
        # No event publishing here. StepManager is the single source of status/progress events.

    async def get_job(self, job_id: str) -> Optional[JobResponse]:
        """Get job by ID with guaranteed connection cleanup."""
        if not await self._ensure_connection_healthy():
            print(f"ERROR: Cannot get job: database connection unhealthy")
            raise RuntimeError("Database connection unavailable")

        try:
            sql = f"SELECT * FROM {self.table} WHERE id = ?"
            result = execute(sql, (job_id,), name="jobs", fetchdf=True)

            if result.empty:
                return None

            row = result.iloc[0]
            return self._row_to_job(row)

        except Exception as e:
            print(f"ERROR: Failed to get job {job_id}: {e}")
            raise

    async def get_job_by_param_hash(self, param_hash: str) -> Optional[JobResponse]:
        """Get job by param_hash with guaranteed connection cleanup."""
        if not await self._ensure_connection_healthy():
            print(f"ERROR: Cannot get job by param_hash: database connection unhealthy")
            raise RuntimeError("Database connection unavailable")

        try:
            sql = f"SELECT * FROM {self.table} WHERE param_hash = ?"
            result = execute(sql, (param_hash,), name="jobs", fetchdf=True)

            if result.empty:
                return None

            row = result.iloc[0]
            return self._row_to_job(row)

        except Exception as e:
            print(f"ERROR: Failed to get job by param_hash {param_hash}: {e}")
            raise

    async def list_jobs(
        self, limit: Optional[int] = None, offset: Optional[int] = None
    ) -> List[JobResponse]:
        """List jobs with optional pagination, filtered by active project.

        Args:
            limit: Maximum number of jobs to return (optional).
            offset: Number of jobs to skip (optional, default 0).

        Returns:
            List[JobResponse]: List of jobs, or slice if pagination provided.
        """
        if not await self._ensure_connection_healthy():
            print(f"ERROR: Cannot list jobs: database connection unhealthy")
            raise RuntimeError("Database connection unavailable")

        try:
            project_id = get_active_project()

            if project_id:
                sql = f"SELECT * FROM {self.table} WHERE project_id = ? ORDER BY created_at DESC"
                params = (project_id,)
            else:
                return []

            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                params = (project_id, limit, offset or 0)

            result = execute(sql, params, name="jobs", fetchdf=True)
            return [self._row_to_job(result.iloc[i]) for i in range(len(result))]

        except Exception as e:
            print(f"ERROR: Failed to list jobs: {e}")
            raise

    async def delete_job(self, job_id: str):
        """Delete job with guaranteed connection cleanup."""
        if not await self._ensure_connection_healthy():
            print(f"ERROR: Cannot delete job: database connection unhealthy")
            raise RuntimeError("Database connection unavailable")

        try:
            sql = f"DELETE FROM {self.table} WHERE id = ?"
            execute_write(sql, (job_id,), name="jobs")

        except Exception as e:
            print(f"ERROR: Failed to delete job {job_id}: {e}")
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
                # CRITICAL FIX: DuckDB stores UTC timestamps as local time
                # So we need to treat naive datetimes as UTC (since we store them as UTC)
                if dt is not None:
                    if dt.tzinfo is None:
                        # If naive, assume it's UTC (since we store UTC timestamps as naive)
                        dt = dt.replace(tzinfo=timezone.utc)
                    else:
                        # If already timezone-aware, convert to UTC
                        dt = dt.astimezone(timezone.utc)
                return dt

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
                outputs=json.loads(row["outputs"]) if row["outputs"] else {},
                progress=convert_value(row["progress"]),
                modifiedAt=convert_value(row["modified_at"]),
            )
            return job
        except Exception as e:
            print(f"DEBUG: Exception in _row_to_job: {type(e).__name__}: {e}")
            print(f"DEBUG: Exception traceback:")
            import traceback

            traceback.print_exc()
            raise
