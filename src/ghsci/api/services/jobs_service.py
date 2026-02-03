"""Jobs service layer."""

import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from ghsci.api.models import JobResponse, RunIndicatorRequest
from ghsci.api.services import job_logs
from ghsci.api.services.job_runner import job_runner
from ghsci.api.services.job_status import emit_job_update, update_job_record
from ghsci.api.services.jobs_store import JobStore
from ghsci.api.utils.job_utils import compute_job_param_hash
from ghsci.utils.paths import compute_job_paths

logger = logging.getLogger(__name__)


class JobsService:
    """Service for managing jobs."""

    async def list_jobs(self) -> List[JobResponse]:
        """List all jobs."""
        async with JobStore() as store:
            return await store.list_jobs()

    async def get_status_counts(self) -> Dict[str, int]:
        """Aggregate job counts by status for monitoring dashboards."""
        async with JobStore() as store:
            return await store.get_status_counts()

    async def get_job(self, job_id: str) -> JobResponse:
        """Get job by ID."""
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if not job:
                raise ValueError(f"Job {job_id} not found")
            return job

    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a job."""
        async with JobStore() as store:
            job = await store.get_job(job_id)

        if not job:
            raise ValueError(f"Job {job_id} not found")

        if job.status in ["completed", "failed", "cancelled"]:
            return False

        job_cancelled = await job_runner.cancel_job(job_id)

        if job_cancelled:
            updated = await update_job_record(
                job_id,
                status="cancelled",
                indicator_id=job.indicator_id,
                error="Job cancelled by user",
            )
            if updated:
                await emit_job_update(
                    updated,
                    job_id=job_id,
                    indicator_id=job.indicator_id,
                    step="cancelled",
                    message="Job cancelled by user",
                    error="Job cancelled by user",
                )
            return True

        return False

    async def create_job_record(
        self,
        indicator_id: str,
        request: RunIndicatorRequest,
        project_id: Optional[str] = None,
        job_id: Optional[str] = None,
        *,
        context: Dict[str, Any],
        run_context: Dict[str, Any],
    ) -> str:
        """Create a new job record.

        Args:
            indicator_id: The ID of the indicator to run.
            request: The request containing parameters and layers.
            project_id: Optional project ID. If not provided, will use active project.
            job_id: Optional job ID. If not provided, will generate a UUID.

        Returns:
            The created job ID.
        """
        # Get project_id if not provided
        if not project_id:
            from ghsci.settings.loader import get_active_project

            project_id = get_active_project()
            if not project_id:
                raise ValueError(
                    "No active project selected. Please select or create a project before running indicators."
                )

        # Context must be provided by the submission snapshot (no runtime config reads).
        if not isinstance(context, dict) or not context:
            raise ValueError("Job context is required and must be a non-empty dict")
        if not isinstance(run_context, dict) or not run_context:
            raise ValueError("run_context is required for job creation")

        # Create param_hash from indicator_id + parameters + layers + context
        # Use shared utility function to ensure consistency with route checks
        param_hash = compute_job_param_hash(
            indicator_id,
            request.parameters or {},
            request.layers or {},
            context=context,
        )

        if not job_id:
            job_id = str(uuid.uuid4())

        # Create JobResponse object with current timestamp
        now = datetime.now(timezone.utc)
        paths = compute_job_paths(
            run_context=run_context, indicator_id=indicator_id, job_id=job_id
        )

        job = JobResponse(
            id=job_id,
            indicator_id=indicator_id,
            param_hash=param_hash,
            status="queued",
            project_id=project_id,
            createdAt=now,
            startedAt=None,
            finishedAt=None,
            error=None,
            outputs=[],
            progress=0.0,
            context=context,
        )
        job_created = False
        log_created = False

        try:
            # Create job in database with explicit diagnostics
            async with JobStore() as store:
                try:
                    from ghsci.settings.core_config import get_db_url

                    db_url = get_db_url()
                except Exception:
                    db_url = "<unknown>"

                logger.info(
                    f"[JobsService.create_job] BEGIN INSERT job_id={job_id} indicator_id={indicator_id} project_id={project_id} db_url={db_url}"
                )

                job = await store.create_job(job)
                job_created = True
                # Ensure we use the persisted job ID from here on
                job_id = job.id

                # Immediate read-back verification using the same store/connection
                try:
                    verify = await store.get_job(job_id)
                    if verify:
                        logger.info(
                            f"[JobsService.create_job] READ-BACK OK job_id={job_id} status={verify.status}"
                        )
                    else:
                        logger.warning(
                            f"[JobsService.create_job] READ-BACK MISSING job_id={job_id}"
                        )
                except Exception as rb_err:
                    logger.error(
                        f"[JobsService.create_job] READ-BACK ERROR job_id={job_id}: {rb_err}",
                        exc_info=True,
                    )

            job_logs.create(paths.log_path, now)

            log_created = True

            # Persist/emit queued state regardless of enqueue mode
            updated = await update_job_record(
                job_id,
                status="queued",
                indicator_id=indicator_id,
                progress=0.0,
            )
            if updated:
                await emit_job_update(
                    updated,
                    job_id=job_id,
                    indicator_id=indicator_id,
                    step="queued",
                    message="Job queued",
                )

        except Exception as e:
            if log_created:
                try:
                    if paths.log_path and os.path.exists(paths.log_path):
                        os.remove(paths.log_path)
                    if paths.job_dir and os.path.exists(paths.job_dir):
                        import shutil

                        shutil.rmtree(paths.job_dir, ignore_errors=True)
                except Exception as cleanup_err:
                    logger.warning(
                        "Failed to cleanup log file for job %s: %s", job_id, cleanup_err
                    )

            if job_created:
                try:
                    async with JobStore() as store:
                        await store.delete_job(job_id)
                except Exception as cleanup_err:
                    logger.warning(
                        "Failed to rollback job record %s: %s", job_id, cleanup_err
                    )

            raise e

        return job_id
