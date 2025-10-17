"""Results API endpoints."""

from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query

from ghsci.api.models import ResultItem
from ghsci.api.services.results_service import ResultsService

router = APIRouter()
results_service = ResultsService()


@router.get("/results", response_model=List[ResultItem])
async def list_results_alias() -> List[ResultItem]:
    """DEPRECATED: alias of /results/all (kept temporarily)."""
    return await results_service.list_results()


@router.get("/results/all", response_model=List[ResultItem])
async def list_results_all() -> List[ResultItem]:
    """List all results (completed jobs only)."""
    return await results_service.list_results()


@router.get("/results/latest", response_model=List[ResultItem])
async def list_results_latest(
    indicator_id: Optional[str] = Query(default=None),
    limit_per_indicator: int = Query(default=1, ge=1, le=10),
) -> List[ResultItem]:
    """Latest successful result(s) per indicator for active project."""
    print(
        f"🔍 /results/latest called with indicator_id={indicator_id}, limit_per_indicator={limit_per_indicator}"
    )
    results = await results_service.list_latest(
        limit_per_indicator=limit_per_indicator, indicator_id=indicator_id
    )
    print(
        f"🔍 /results/latest returning {len(results)} results: {[r.job_id for r in results]}"
    )
    return results


@router.get("/results/{job_id}", response_model=List[ResultItem])
async def get_job_results(job_id: str) -> List[ResultItem]:
    """Get results for a specific job."""
    results = await results_service.get_job_results(job_id)
    if not results:
        raise HTTPException(status_code=404, detail="No results found for this job")
    return results
