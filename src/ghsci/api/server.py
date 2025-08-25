"""FastAPI server for GHSCI API."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from ghsci.api.routes import health, indicators, jobs, results, settings as settings_router, websocket, projects
from ghsci.settings import settings
from ghsci.utils.migration import run_migrations
from contextlib import asynccontextmanager
from ghsci.api.services.job_runner import job_runner

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.user.ensure_directories()
    run_migrations(settings.core.db_url, settings.core.migrations_dir)
    run_migrations(settings.core.db_jobs_url, settings.core.migrations_dir)
    # Start in-process job runner
    job_runner.start()
    yield
    # Graceful shutdown
    import asyncio
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        pass
    finally:
        # Ensure runner is stopped
        try:
            import anyio
            anyio.from_thread.run(asyncio.run, job_runner.stop())
        except Exception:
            # Best-effort stop in this context
            pass

app = FastAPI(
    title="GHSCI API",
    description="Geospatial Health and Sustainability City Indicators API",
    version="0.1.0",
    lifespan=lifespan
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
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
