"""Results API endpoints."""

from fastapi import APIRouter, HTTPException
from typing import List
from ghsci.api.models import ResultItem

router = APIRouter()


@router.get("/results", response_model=List[ResultItem])
async def list_results() -> List[ResultItem]:
    """List all results."""
    # TODO: Implement actual results listing
    return []


@router.get("/results/job/{job_id}", response_model=List[ResultItem])
async def get_job_results(job_id: str) -> List[ResultItem]:
    """Get results for a specific job."""
    # TODO: Implement actual job results retrieval
    return []
