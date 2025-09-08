"""Jobs service layer."""

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from ghsci.api.models import JobResponse, RunIndicatorRequest
from ghsci.api.services.job_logs_store import JobLogStore
from ghsci.api.services.job_runner import job_runner
from ghsci.api.services.jobs_store import JobStore
from ghsci.settings import settings


class JobsService:
    """Service for managing jobs."""

    def __init__(self):
        pass

    async def list_jobs(self) -> List[JobResponse]:
        """List all jobs."""
        async with JobStore() as store:
            jobs = await store.list_jobs()
            return [JobResponse.model_validate(job.model_dump()) for job in jobs]

    async def get_job(self, job_id: str) -> JobResponse:
        """Get job by ID."""
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if not job:
                raise ValueError(f"Job {job_id} not found")
            return JobResponse.model_validate(job.model_dump())

    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a job."""
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if not job:
                raise ValueError(f"Job {job_id} not found")

            if job.status in ["completed", "failed", "cancelled"]:
                return False

            # CRITICAL FIX: Actually cancel the running job
            job_cancelled = await job_runner.cancel_job(job_id)

            if job_cancelled:
                # Update job status to cancelled with proper timestamps
                job.status = "cancelled"
                job.error = "Job cancelled by user"
                job.finishedAt = datetime.now(
                    timezone.utc
                )  # TIMESTAMP: Set completion time
                job.modifiedAt = datetime.now(
                    timezone.utc
                )  # TIMESTAMP: Update modification time
                await store.update_job(job)
                return True

            return False

    async def create_job(self, indicator_id: str, request: RunIndicatorRequest) -> str:
        """Create a new job."""
        job_id = str(uuid.uuid4())

        # Create param_hash from indicator_id + parameters + layers
        param_data = {
            "indicator_id": indicator_id,
            "parameters": request.parameters or {},
            "layers": {k: v.model_dump() for k, v in (request.layers or {}).items()},
        }
        param_hash = hashlib.sha256(
            json.dumps(param_data, sort_keys=True).encode()
        ).hexdigest()

        # Create JobResponse object with current timestamp
        now = datetime.now(timezone.utc)
        job = JobResponse(
            id=job_id,
            indicator_id=indicator_id,  # Add the missing indicator_id field
            param_hash=param_hash,
            status="queued",
            createdAt=now,
            startedAt=None,
            finishedAt=None,
            error=None,
            outputs={},
            progress=0.0,
            modifiedAt=now,
        )

        # CRITICAL FIX: Wrap in transaction-like behavior with rollback
        job_created = False
        log_created = False

        try:
            # Create job in database
            async with JobStore() as store:
                job = await store.create_job(job)
                job_created = True

            # Create log entry
            log_dir = Path(settings.core.output_dir) / settings.user.region / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / f"job_{job_id}.log"

            async with JobLogStore() as log_store:
                await log_store.create_log_entry(job_id, str(log_path))
                log_created = True

            # Enqueue job for execution
            try:
                job_runner.enqueue(job_id, indicator_id, request.model_dump())
            except RuntimeError as e:
                # If job runner is not active, mark job as failed
                async with JobStore() as store:
                    job.status = "failed"
                    job.error = str(e)
                    job.finishedAt = datetime.now(
                        timezone.utc
                    )  # TIMESTAMP: Set completion time
                    job.modifiedAt = datetime.now(
                        timezone.utc
                    )  # TIMESTAMP: Update modification time
                    await store.update_job(job)
                raise

        except Exception as e:
            # CRITICAL FIX: Rollback on any failure
            if log_created:
                try:
                    async with JobLogStore() as log_store:
                        await log_store.delete_log_by_job_id(job_id)
                except Exception:
                    pass  # Log cleanup failure is not critical

            if job_created:
                try:
                    async with JobStore() as store:
                        await store.delete_job(job_id)
                except Exception:
                    pass  # Job cleanup failure is not critical

            raise e

        return job_id
