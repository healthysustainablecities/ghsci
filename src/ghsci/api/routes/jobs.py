"""Jobs API endpoints."""

import os
import shutil
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Body, HTTPException, Query, status
from fastapi.responses import Response

from ghsci.api.models import JobResponse, JobUpdateRequest
from ghsci.api.services import job_logs
from ghsci.api.services.job_paths_resolver import resolve_job_paths_from_job_id
from ghsci.api.services.jobs_service import JobsService
from ghsci.api.services.jobs_store import JobStore

router = APIRouter()


@router.get("/jobs", response_model=List[JobResponse])
async def list_jobs(
    status: Optional[str] = Query(
        None,
        description="Filter by status: 'active', 'completed', 'failed', or specific status",
    )
) -> List[JobResponse]:
    async with JobStore() as store:
        return await store.list_jobs(status=status)


@router.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: str) -> JobResponse:
    try:
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if not job:
                # Log minimal diagnostics for visibility of 404 cases
                try:
                    from ghsci.settings.core_config import get_db_url

                    db_url = get_db_url()
                except Exception:
                    db_url = "<unknown>"
                # Avoid leaking internals in response; only log server-side
                print(f"WARN: Job not found: job_id={job_id} db_url={db_url}")
                raise HTTPException(status_code=404, detail="Job not found")
            return job
    except HTTPException:
        # Re-raise HTTP exceptions (like 404)
        raise
    except RuntimeError as e:
        if "Database connection unavailable" in str(e):
            raise HTTPException(
                status_code=503, detail="Database temporarily unavailable"
            )
        raise HTTPException(status_code=500, detail="Internal server error")
    except Exception as e:
        print(f"ERROR: Unexpected error getting job {job_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete("/jobs")
async def delete_all_jobs() -> dict:
    """Delete all jobs for the active project."""
    try:
        async with JobStore() as store:
            deleted_count = await store.delete_all_jobs()
        return {"deleted_count": deleted_count}
    except Exception as e:
        print(f"ERROR: Failed to delete all jobs: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete("/jobs/truncate")
async def truncate_jobs() -> dict:
    """Delete ALL jobs (global wipe).

    Use this when outputs schema changes and legacy rows are incompatible.
    """
    try:
        async with JobStore() as store:
            deleted_count = await store.truncate_jobs_table()
        return {"deleted_count": deleted_count}
    except Exception as e:
        print(f"ERROR: Failed to truncate jobs: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete(
    "/jobs/{job_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def cancel_job(job_id: str) -> Response:
    try:
        # Resolve job first for consistent 404s and status checks
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if not job:
                raise HTTPException(status_code=404, detail="Job not found")

        # Best-effort: cancel running/queued job before deleting artifacts
        try:
            if job.status not in ["completed", "failed", "cancelled"]:
                await JobsService().cancel_job(job_id)
        except Exception as e:
            print(f"Warning: Failed to cancel job {job_id}: {e}")

        # Best-effort: delete log + job output directory using canonical resolver
        try:
            paths = await resolve_job_paths_from_job_id(job_id)
            try:
                if paths.log_path and os.path.exists(paths.log_path):
                    os.remove(paths.log_path)
            except OSError as e:
                print(f"Warning: Could not remove log file {paths.log_path}: {e}")
            try:
                if paths.job_dir and os.path.exists(paths.job_dir):
                    shutil.rmtree(paths.job_dir, ignore_errors=True)
            except Exception as e:
                print(f"Warning: Could not remove job dir {paths.job_dir}: {e}")
        except Exception as log_error:
            print(f"Warning: Error resolving paths for job {job_id}: {log_error}")

        # Then delete the job (after logs are removed)
        async with JobStore() as store:
            await store.delete_job(job_id)

        return Response(status_code=status.HTTP_204_NO_CONTENT)

    except HTTPException:
        # Re-raise HTTP exceptions (like 404)
        raise
    except Exception as e:
        print(f"ERROR: Unexpected error cancelling job {job_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Internal server error: {str(e)}")


@router.get("/jobs/{job_id}/log")
async def get_job_log(job_id: str):
    try:
        paths = await resolve_job_paths_from_job_id(job_id)
    except Exception:
        raise HTTPException(status_code=404, detail="Log file not found for this job.")
    log_text = job_logs.read(paths.log_path)
    if not log_text:
        raise HTTPException(status_code=404, detail="Log file not found for this job.")
    return {"log": log_text}


@router.patch("/jobs/{job_id}", response_model=JobResponse)
async def update_job(job_id: str, update: JobUpdateRequest = Body(...)):
    async with JobStore() as store:
        job = await store.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        updated = job.model_copy()
        # Exclude modifiedAt (removed field) from updates for backward compatibility
        update_dict = update.model_dump(exclude_unset=True, exclude={"modifiedAt"})
        for field, value in update_dict.items():
            setattr(updated, field, value)
        await store.update_job(updated)
        return updated
