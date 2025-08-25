"""FastAPI server for GHSCI API."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from ghsci.api.routes import health, indicators, jobs, results, settings as settings_router, websocket, projects
from ghsci.settings import settings
from ghsci.utils.migration import run_migrations
from contextlib import asynccontextmanager
from ghsci.api.services.job_runner import job_runner
from ghsci.api.services.jobs_event_bus import job_event_bus

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.user.ensure_directories()
    run_migrations(settings.core.db_url, settings.core.migrations_dir)
    run_migrations(settings.core.db_jobs_url, settings.core.migrations_dir)
    
    # Start job runner before serving requests
    await job_runner.start()
    
    yield
    
    # Stop job runner after all requests are done with error handling
    try:
        await job_runner.stop()
    except Exception:
        # Log the error but don't fail the shutdown
        import logging
        logging.getLogger(__name__).error("Failed to stop job runner gracefully", exc_info=True)
    
    # CRITICAL FIX: Shutdown event bus to clean up WebSocket subscribers
    try:
        await job_event_bus.shutdown()
    except Exception:
        import logging
        logging.getLogger(__name__).error("Failed to shutdown job event bus gracefully", exc_info=True)

app = FastAPI(
    title="GHSCI API",
    description="Geospatial Health and Sustainability City Indicators API",
    version=settings.core.api_version,
    lifespan=lifespan
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.core.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(health, prefix="/api/v1", tags=["health"])
app.include_router(indicators, prefix="/api/v1", tags=["indicators"])
app.include_router(jobs, prefix="/api/v1", tags=["jobs"])
app.include_router(results, prefix="/api/v1", tags=["results"])
app.include_router(settings_router, prefix="/api/v1", tags=["settings"])
app.include_router(websocket, prefix="/api/v1/ws", tags=["websocket"])
app.include_router(projects, prefix="/api/v1", tags=["projects"])

@app.get("/")
async def root():
    """Root endpoint."""
    return {"message": "GHSCI API is running"}
