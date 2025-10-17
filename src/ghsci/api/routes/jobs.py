"""Jobs API endpoints."""

import os
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Body, HTTPException

from ghsci.api.models import JobResponse, JobUpdateRequest
from ghsci.api.services import job_logs
from ghsci.api.services.jobs_store import JobStore

router = APIRouter()


@router.get("/jobs", response_model=List[JobResponse])
async def list_jobs() -> List[JobResponse]:
    async with JobStore() as store:
        return await store.list_jobs()


@router.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: str) -> JobResponse:
    try:
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if not job:
                raise HTTPException(status_code=404, detail="Job not found")
            return job
    except RuntimeError as e:
        if "Database connection unavailable" in str(e):
            raise HTTPException(
                status_code=503, detail="Database temporarily unavailable"
            )
        raise HTTPException(status_code=500, detail="Internal server error")
    except Exception as e:
        print(f"ERROR: Unexpected error getting job {job_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete("/jobs/{job_id}")
async def cancel_job(job_id: str) -> dict:
    try:
        # First, handle log deletion (best-effort)
        try:
            p = job_logs.path(job_id)
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError as e:
                    print(f"Warning: Could not remove log file {p}: {e}")
            # No DB metadata to delete anymore
        except Exception as log_error:
            print(f"Warning: Error handling log deletion for job {job_id}: {log_error}")
            # Continue with job deletion even if log handling fails

        # Then delete the job (after logs are removed)
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if not job:
                raise HTTPException(status_code=404, detail="Job not found")
            await store.delete_job(job_id)

        return {"message": f"Job {job_id} and its logs cancelled/deleted"}

    except HTTPException:
        # Re-raise HTTP exceptions (like 404)
        raise
    except Exception as e:
        print(f"ERROR: Unexpected error cancelling job {job_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Internal server error: {str(e)}")


@router.get("/jobs/{job_id}/log")
async def get_job_log(job_id: str):
    log_text = job_logs.read(job_id)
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
        for field, value in update.model_dump(exclude_unset=True).items():
            setattr(updated, field, value)
        updated.modifiedAt = datetime.now(timezone.utc)
        await store.update_job(updated)
        return updated
