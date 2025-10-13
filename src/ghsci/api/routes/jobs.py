"""Jobs API endpoints."""

import os
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Body, HTTPException

from ghsci.api.models import JobResponse, JobUpdateRequest
from ghsci.api.services.job_logs_store import JobLogStore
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
        # First, handle log deletion to avoid foreign key constraint violations
        try:
            async with JobLogStore() as log_store:
                # Get all log entries for this job (there might be multiple)
                log_entry = await log_store.get_log_by_job_id(job_id)
                if log_entry and log_entry.log_path:
                    # Check if file exists before trying to remove it
                    if os.path.exists(log_entry.log_path):
                        try:
                            os.remove(log_entry.log_path)
                        except OSError as e:
                            print(
                                f"Warning: Could not remove log file {log_entry.log_path}: {e}"
                            )
                            # Continue with deletion even if file removal fails

                # Delete ALL log entries for this job from database
                # Use a more robust deletion approach
                try:
                    await log_store.delete_log_by_job_id(job_id)
                except Exception as delete_error:
                    print(
                        f"Warning: Error deleting log entries for job {job_id}: {delete_error}"
                    )
                    # Try alternative deletion method
                    try:
                        from ghsci.spatial.storage.connection_manager import execute

                        execute(
                            f"DELETE FROM job_logs WHERE job_id = ?",
                            (job_id,),
                            name="jobs",
                        )
                    except Exception as alt_error:
                        print(
                            f"Warning: Alternative log deletion also failed: {alt_error}"
                        )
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
    async with JobLogStore() as log_store:
        log_entry = await log_store.get_log_by_job_id(job_id)
        if not log_entry:
            raise HTTPException(
                status_code=404, detail="Log entry not found for this job."
            )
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
