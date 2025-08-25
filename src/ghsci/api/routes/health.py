"""Health check endpoint."""

from fastapi import APIRouter
from ghsci.api.models import HealthResponse
from datetime import datetime, timezone

router = APIRouter()


@router.get("/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    """Health check endpoint."""
    return HealthResponse(status="healthy")

@router.get("/health/db")
async def database_health():
    """Check database connection health."""
    try:
        from ghsci.spatial.storage.connection_manager import _pool
        
        # Check if we can get a connection
        status = _pool.get_pool_status()
        
        # Try a simple query
        from ghsci.spatial.storage.connection_manager import execute
        result = execute("SELECT 1", name='jobs', fetchdf=True)
        
        return {
            "status": "healthy",
            "database": "available",
            "pool_status": status,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        return {
            "status": "unhealthy",
            "database": "unavailable",
            "error": str(e),
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
