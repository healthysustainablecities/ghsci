"""Results API endpoints."""

from typing import List

from fastapi import APIRouter, HTTPException

from ghsci.api.models import ResultItem
from ghsci.api.services.results_service import ResultsService

router = APIRouter()
results_service = ResultsService()


@router.get("/results", response_model=List[ResultItem])
async def list_results() -> List[ResultItem]:
    """List all results."""
    return await results_service.list_results()


@router.get("/results/{job_id}", response_model=List[ResultItem])
async def get_job_results(job_id: str) -> List[ResultItem]:
    """Get results for a specific job."""
    results = await results_service.get_job_results(job_id)
    if not results:
        raise HTTPException(status_code=404, detail="No results found for this job")
    return results
