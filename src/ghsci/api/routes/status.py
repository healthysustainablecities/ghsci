"""Status check endpoint."""

from fastapi import APIRouter

from ghsci.api.models import StatusResponse

router = APIRouter()


@router.get(
    "/status",
    response_model=StatusResponse,
    summary="API Status Check",
    description="Returns the current API status for monitoring.",
)
async def status_check() -> StatusResponse:
    """API status check endpoint."""
    return StatusResponse(status="ok")
