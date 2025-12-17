"""Results API endpoints."""

import logging
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import Response

from ghsci.api.models import ResultItem
from ghsci.api.services.results_service import (
    DatabaseUnavailable,
    InvalidJobId,
    JobNotFound,
    NoOutputs,
    ResultFilesMissing,
    ResultsService,
)

logger = logging.getLogger(__name__)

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
    # removed verbose debug print
    results = await results_service.list_latest(
        limit_per_indicator=limit_per_indicator, indicator_id=indicator_id
    )
    # removed verbose debug print
    return results


@router.get("/results/{job_id}", response_model=List[ResultItem])
async def get_job_results(
    job_id: str, debug: bool = Query(default=False)
) -> List[ResultItem]:
    """Get results for a specific job with accurate error mapping.

    Set `?debug=true` to include diagnostics in error responses.
    """
    try:
        results = await results_service.get_job_results(job_id)
        return results
    except InvalidJobId as e:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "INVALID_JOB_ID",
                "message": str(e),
                **({"details": e.diagnostics} if debug else {}),
            },
        )
    except JobNotFound as e:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "JOB_NOT_FOUND",
                "message": str(e),
                **({"details": e.diagnostics} if debug else {}),
            },
        )
    except NoOutputs as e:
        # 422 if logically invalid, 409 if visibility/race (route uses 422 by default)
        raise HTTPException(
            status_code=422,
            detail={
                "code": "NO_OUTPUTS",
                "message": str(e),
                **({"details": e.diagnostics} if debug else {}),
            },
        )
    except ResultFilesMissing as e:
        raise HTTPException(
            status_code=424,
            detail={
                "code": "RESULT_FILES_MISSING",
                "message": str(e),
                **({"details": e.diagnostics} if debug else {}),
            },
        )
    except DatabaseUnavailable as e:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "DB_UNAVAILABLE",
                "message": str(e),
                **({"details": e.diagnostics} if debug else {}),
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            f"Unexpected error for results of job {job_id}: {e}", exc_info=True
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "INTERNAL_ERROR",
                "message": "Unexpected error",
                **({"details": {"job_id": job_id}} if debug else {}),
            },
        )


@router.delete(
    "/results/{job_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete results for a job",
    description="Deletes result files from filesystem and clears outputs from job record. Does not delete the job itself.",
)
async def delete_job_results(job_id: str) -> Response:
    """Delete result files for a job and clear outputs from job record.

    This endpoint:
    - Deletes all result files from the filesystem
    - Removes empty job output directories
    - Clears the outputs field from the job record
    - Does NOT delete the job itself (use DELETE /api/v1/jobs/{job_id} for that)
    """
    try:
        result = await results_service.delete_result(job_id)

        if not result.get("deleted_files"):
            # No files were deleted, but that's ok - maybe they were already gone
            logger.warning(f"No files deleted for job {job_id} - files may not exist")

        return Response(status_code=status.HTTP_204_NO_CONTENT)

    except ValueError as e:
        # Job not found
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Error deleting results for job {job_id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to delete results: {str(e)}",
        )
