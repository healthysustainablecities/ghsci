"""FastAPI server for GHSCI API."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from ghsci.api.routes import indicators, jobs, projects, results
from ghsci.api.routes import settings as settings_router
from ghsci.api.routes import sse, status, tiles
from ghsci.api.routes.geocoding import router as geocoding_router
from ghsci.api.services.job_runner import job_runner
from ghsci.settings import settings
from ghsci.settings.example_defaults import initialize_example_project
from ghsci.utils.migration import run_migrations


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.user.ensure_directories()
    run_migrations(settings.core.db_url, settings.core.migrations_dir)
    run_migrations(settings.core.db_jobs_url, settings.core.migrations_dir)

    # Initialize example project on first launch
    initialize_example_project()

    # Start job runner before serving requests
    await job_runner.start()

    yield

    # Stop job runner after all requests are done with error handling
    try:
        await job_runner.stop()
    except Exception:
        # Log the error but don't fail the shutdown
        import logging

        logging.getLogger(__name__).error(
            "Failed to stop job runner gracefully", exc_info=True
        )

    # CRITICAL FIX: Shutdown event bus to clean up SSE subscribers
    try:
        from ghsci.api.services.event_bus import event_bus

        await event_bus.shutdown()
    except Exception:
        import logging

        logging.getLogger(__name__).error(
            "Failed to shutdown event bus gracefully", exc_info=True
        )


app = FastAPI(
    title="GHSCI API",
    description="Geospatial Health and Sustainability City Indicators API",
    version=settings.core.api_version,
    lifespan=lifespan,
    docs_url="/docs",  # Swagger UI (default)
    redoc_url="/redoc",  # Redoc UI
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.core.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# Enable gzip for compressible responses (e.g., JSON like /tiles/info). Images are skipped automatically by clients.
app.add_middleware(GZipMiddleware, minimum_size=1024)

# Include routers
app.include_router(status, prefix="/api/v1", tags=["status"])
app.include_router(indicators, prefix="/api/v1", tags=["indicators"])
app.include_router(jobs, prefix="/api/v1", tags=["jobs"])
app.include_router(results, prefix="/api/v1", tags=["results"])
app.include_router(settings_router, prefix="/api/v1", tags=["settings"])
app.include_router(sse, prefix="/api/v1/sse", tags=["sse"])
app.include_router(projects, prefix="/api/v1", tags=["projects"])
app.include_router(tiles, prefix="/api/v1", tags=["tiles"])
app.include_router(geocoding_router, tags=["geocoding"])
from ghsci.api.routes.vectors import router as vectors_router

app.include_router(vectors_router, prefix="/api/v1", tags=["vectors"])

# Unified exception handler for consistent error responses
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ghsci.api.models import ErrorResponse


@app.exception_handler(HTTPException)
async def http_exception_handler(request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content=ErrorResponse(detail=exc.detail).model_dump(),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content=ErrorResponse(
            detail="Validation error", code="VALIDATION"
        ).model_dump(),
    )


# Serve output directory as static rasters (HTTP range requests supported by Starlette)
# Note: This will serve from the active project's output directory
from ghsci.settings.loader import get_project_output_dir

try:
    project_output_dir = get_project_output_dir()
    app.mount(
        "/api/v1/static/rasters",
        StaticFiles(directory=project_output_dir, html=False),
        name="rasters",
    )
except RuntimeError:
    # No active project - mount a placeholder directory
    from pathlib import Path

    placeholder_dir = Path("/tmp/ghsci_no_project")
    placeholder_dir.mkdir(exist_ok=True)
    app.mount(
        "/api/v1/static/rasters",
        StaticFiles(directory=placeholder_dir, html=False),
        name="rasters",
    )


# Add long-lived caching for static rasters (clients/CDNs can cache aggressively)
@app.middleware("http")
async def add_cache_headers(request: Request, call_next):
    response = await call_next(request)
    try:
        if (
            request.url.path.startswith("/api/v1/static/rasters/")
            and response.status_code == 200
        ):
            # Don't override if already set
            if "cache-control" not in response.headers:
                response.headers[
                    "Cache-Control"
                ] = "public, max-age=31536000, immutable"
    except Exception:
        # If anything goes wrong, return response as-is
        return response
    return response


@app.get("/")
async def root():
    """Root endpoint."""
    return {"message": "GHSCI API is running"}
