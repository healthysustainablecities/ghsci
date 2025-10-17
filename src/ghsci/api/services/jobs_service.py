"""Jobs service layer."""

import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import List

from ghsci.api.models import JobEvent, JobResponse, RunIndicatorRequest
from ghsci.api.services import job_logs
from ghsci.api.services.event_bus import event_bus
from ghsci.api.services.job_runner import job_runner
from ghsci.api.services.jobs_store import JobStore
from ghsci.settings import settings

logger = logging.getLogger(__name__)


class JobsService:
    """Service for managing jobs."""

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
        job_created = False
        log_created = False

        try:
            # Create job in database
            async with JobStore() as store:
                job = await store.create_job(job)
                job_created = True

            region_name = settings.user.region.name

            job_logs.create(job_id, indicator_id, region_name, now)

            log_created = True

            # Enqueue job for execution
            try:
                job_runner.enqueue(job_id, indicator_id, request.model_dump())

                # Emit immediate 'queued' status and 0% progress so UI updates instantly
                try:
                    await event_bus.publish(
                        JobEvent(
                            type="status",
                            job_id=job_id,
                            indicator=indicator_id,
                            data={
                                "step": "queued",
                                "message": "Job queued",
                                "indicator": indicator_id,
                            },
                        )
                    )
                    await event_bus.publish(
                        JobEvent(
                            type="progress",
                            job_id=job_id,
                            indicator=indicator_id,
                            data={
                                "step": "queued",
                                "progress": 0.0,
                                "indicator": indicator_id,
                            },
                        )
                    )
                except Exception:
                    # If SSE publish fails, continue; REST remains source of truth
                    logger.warning(
                        "Failed to publish immediate queued events for %s",
                        job_id,
                        exc_info=True,
                    )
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
                # Publish error event so UI reflects failure immediately
                try:
                    from ghsci.api.services.event_bus import event_bus

                    await event_bus.publish(
                        JobEvent(
                            type="error",
                            job_id=job_id,
                            indicator=indicator_id,
                            data={"error": str(e), "indicator": indicator_id},
                        )
                    )
                except Exception:
                    pass
                raise

        except Exception as e:
            if log_created:
                try:
                    p = job_logs.path(job_id)
                    if p and os.path.exists(p):
                        os.remove(p)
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
