"""Settings API endpoints."""

from fastapi import APIRouter
from ghsci.api.models import SettingsResponse

router = APIRouter()


@router.get("/settings", response_model=SettingsResponse)
async def get_settings() -> SettingsResponse:
    """Get application settings."""
    # TODO: Implement actual settings retrieval
    return SettingsResponse(config={})
