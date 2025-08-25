"""Jobs API endpoints."""

from fastapi import APIRouter, HTTPException, Body
from typing import List
from ghsci.api.models import JobResponse, JobUpdateRequest
from ghsci.api.services.jobs_store import JobStore
from ghsci.api.services.job_logs_store import JobLogStore
import os
from datetime import datetime, timezone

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
            raise HTTPException(status_code=503, detail="Database temporarily unavailable")
        raise HTTPException(status_code=500, detail="Internal server error")
    except Exception as e:
        print(f"ERROR: Unexpected error getting job {job_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.delete("/jobs/{job_id}")
async def cancel_job(job_id: str) -> dict:
    async with JobStore() as store:
        job = await store.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        await store.delete_job(job_id)
    async with JobLogStore() as log_store:
        log_entry = await log_store.get_log_by_job_id(job_id)
        if log_entry and os.path.exists(log_entry.log_path):
            os.remove(log_entry.log_path)
        await log_store.delete_log_by_job_id(job_id)
    return {"message": f"Job {job_id} and its logs cancelled/deleted"}

@router.get("/jobs/{job_id}/log")
async def get_job_log(job_id: str):
    async with JobLogStore() as log_store:
        log_entry = await log_store.get_log_by_job_id(job_id)
        if not log_entry:
            raise HTTPException(status_code=404, detail="Log entry not found for this job.")
        log_path = log_entry.log_path
        if not os.path.exists(log_path):
            raise HTTPException(status_code=404, detail="Log file not found on disk.")
        try:
            with open(log_path, "r") as f:
                return {"log": f.read()}
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to read log file: {e}")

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
