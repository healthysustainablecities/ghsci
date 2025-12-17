from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from ghsci.api.models import JobResponse
from ghsci.api.services.job_stream import job_stream
from ghsci.api.services.jobs_store import JobStore

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
STATUS_TRANSITIONS = {
    "queued": {"queued", "running", "failed", "cancelled"},
    "running": {"running", "completed", "failed", "cancelled"},
    "completed": {"completed"},
    "failed": {"failed"},
    "cancelled": {"cancelled"},
}


async def update_job_record(
    job_id: str,
    *,
    status: Optional[str] = None,
    indicator_id: Optional[str] = None,
    progress: Optional[float] = None,
    error: Optional[str] = None,
    outputs: Optional[Dict[str, Any]] = None,
) -> Optional[JobResponse]:
    """Persist job status/progress updates without emitting SSE events."""

    async with JobStore() as store:
        job = await store.get_job(job_id)
        if job is None:
            logger.warning("Job %s not found while persisting status", job_id)
            return None

        indicator = indicator_id or job.indicator_id
        dirty = False

        if status and status != job.status:
            current = job.status or "queued"
            allowed = STATUS_TRANSITIONS.get(current, set())
            if status not in allowed:
                logger.warning(
                    "Ignoring invalid status transition %s -> %s for job %s",
                    current,
                    status,
                    job_id,
                )
            else:
                job.status = status
                dirty = True
                now = datetime.now(timezone.utc)
                if status == "running" and job.startedAt is None:
                    job.startedAt = now
                if status in TERMINAL_STATUSES:
                    if job.startedAt is None:
                        job.startedAt = now
                    if job.finishedAt is None:
                        job.finishedAt = now

        if progress is not None and job.progress != progress:
            job.progress = progress
            dirty = True

        if error is not None and job.error != error:
            job.error = error
            dirty = True

        if outputs is not None:
            job.outputs = outputs
            dirty = True

        if dirty:
            await store.update_job(job)

    # Best-effort: mirror job status into DAG task metadata (Stage 1).
    # Jobs are the source of truth; tasks are derived metadata used by the scheduler.
    if status is not None:
        try:
            from ghsci.api.services.run_store import RunStore

            # Only propagate statuses we store in tasks table
            if status in (
                "queued",
                "enqueued",
                "running",
                "completed",
                "failed",
                "cancelled",
            ):
                RunStore().set_task_status_from_job(
                    job_id=job_id,
                    status=status,
                    # timestamps are managed in executor/scheduler; keep best-effort here
                )
        except Exception:
            # Task table may not exist (legacy deployments) or job may not belong to a DAG run.
            pass

    return job


async def emit_job_update(
    job: JobResponse,
    *,
    job_id: Optional[str] = None,
    indicator_id: Optional[str] = None,
    step: Optional[str] = None,
    message: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    """Emit a job update event to SSE listeners."""
    update: Dict[str, Any] = {
        "job_id": job_id or job.id,
        "indicator_id": indicator_id or job.indicator_id,
        "status": job.status,
        "step": step,
        "message": message or "",
        "progress": job.progress,
        "error": error or job.error,
        "outputs": job.outputs,
        "project_id": job.project_id,
        "startedAt": job.startedAt.isoformat() if job.startedAt else None,
        "finishedAt": job.finishedAt.isoformat() if job.finishedAt else None,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    try:
        await job_stream.publish(update)
    except Exception:
        logger.exception("Failed to publish job update for %s", job.id)
