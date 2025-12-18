"""FastAPI server for GHSCI API."""

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from ghsci.api.routes import indicators, jobs, projects, results
from ghsci.api.routes import settings as settings_router
from ghsci.api.routes import sse, status, tiles
from ghsci.api.routes.geocoding import router as geocoding_router
from ghsci.api.services.job_runner import job_runner
from ghsci.api.services.task_scheduler import TaskScheduler
from ghsci.settings.example_defaults import initialize_example_project
from ghsci.utils.migration import run_migrations


def _log_shutdown_step_start(label: str) -> float:
    logging.getLogger(__name__).info(f"shutdown: {label} start")
    return time.perf_counter()


def _log_shutdown_step_end(label: str, start_ts: float) -> None:
    elapsed_ms = int((time.perf_counter() - start_ts) * 1000)
    logging.getLogger(__name__).info(f"shutdown: {label} ok ({elapsed_ms}ms)")


async def _await_with_timeout(coro, label: str, timeout: float = 5.0) -> None:
    start_ts = _log_shutdown_step_start(label)
    try:
        await asyncio.wait_for(coro, timeout=timeout)
        _log_shutdown_step_end(label, start_ts)
    except asyncio.TimeoutError:
        logging.getLogger(__name__).warning(
            f"shutdown: {label} timeout after {timeout}s"
        )
    except Exception:
        logging.getLogger(__name__).exception(f"shutdown: {label} error")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger = logging.getLogger(__name__)

    # Import settings inside lifespan to avoid circular imports during module initialization
    import ghsci.settings as settings_mod

    state = settings_mod.get_settings()
    state.user.ensure_directories()

    # Verify database connections are working (lazy initialization via get_connection)
    logger.info("Verifying database connections...")
    from ghsci.db.conn import execute_read

    try:
        execute_read("SELECT 1 AS health_check")
        logger.info("Database connections verified successfully")
    except Exception as e:
        logger.error(f"Database connection health check failed: {e}")
        raise

    run_migrations(state.core.db_url, state.core.migrations_dir)

    # Initialize example project on first launch (guarded by env)
    if os.getenv("GHSCI_INIT_EXAMPLE", "true").lower() in ("1", "true", "yes"):
        initialize_example_project()

    # Explicitly mark server as not shutting down on startup
    app.state.is_shutting_down = False

    # Initialize shared GeocodingService (fail fast if misconfigured)
    try:
        from ghsci.services.geocoding.nominatim_client import GeocodingService

        app.state.geocoding_service = GeocodingService()
    except Exception:
        logger = logging.getLogger(__name__)
        logger.exception("Failed to initialize GeocodingService")
        raise

    # Start job runner before serving requests
    await job_runner.start()

    # Start global task scheduler (Stage 1 DAG)
    try:
        app.state.task_scheduler = TaskScheduler()
        await app.state.task_scheduler.start()
    except Exception:
        logger.exception("Failed to start TaskScheduler")
        raise

    yield

    # Signal shutdown to short-circuit long-lived endpoints (e.g., SSE)
    app.state.is_shutting_down = True

    # Stop job runner (time-bounded)
    try:
        # Stop scheduler first to prevent new enqueues during shutdown
        try:
            sched = getattr(app.state, "task_scheduler", None)
            if sched is not None:
                await _await_with_timeout(
                    sched.stop(), "task-scheduler.stop", timeout=5.0
                )
        except Exception:
            logging.getLogger(__name__).exception("shutdown: task-scheduler.stop error")

        await _await_with_timeout(job_runner.stop(), "job-runner.stop", timeout=5.0)
    except Exception:
        # Best-effort: do not fail shutdown
        logging.getLogger(__name__).exception("shutdown: job-runner.stop fatal error")

    # Close DB connections/pools
    try:
        from ghsci.db.conn import db_manager

        start_ts = _log_shutdown_step_start("db.close_all")
        db_manager.close()
        _log_shutdown_step_end("db.close_all", start_ts)
    except Exception:
        logging.getLogger(__name__).exception("shutdown: db.close_all error")

    # (Dev only) snapshot pending asyncio tasks count
    try:
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        logging.getLogger(__name__).info(
            f"shutdown: asyncio pending tasks: {len(pending)}"
        )
    except Exception:
        pass

    # Optional: force immediate process exit if requested (last resort)
    try:
        if os.getenv("GHSCI_FORCE_EXIT", "false").lower() in ("1", "true", "yes"):
            logging.getLogger(__name__).warning(
                "shutdown: forcing process exit by env flag"
            )
            import sys

            sys.exit(0)
    except Exception:
        pass

    # Close shared GeocodingService
    try:
        svc = getattr(app.state, "geocoding_service", None)
        if svc is not None:
            await _await_with_timeout(svc.aclose(), "geocoding.close", timeout=5.0)
    except Exception:
        logging.getLogger(__name__).exception("shutdown: geocoding.close error")


# Create app with minimal config to avoid circular imports during module initialization
app = FastAPI(
    title="GHSCI API",
    description="Geospatial Health and Sustainability City Indicators API",
    version="0.1.0",  # Will be overridden by settings during startup if needed
    lifespan=lifespan,
    docs_url="/docs",  # Swagger UI (default)
    redoc_url="/redoc",  # Redoc UI
)

# CORS middleware - use permissive defaults during initialization
# Actual settings will be applied during lifespan startup
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:3001",
        "http://localhost:3004",
        "http://localhost:3006",
        "http://localhost:5173",
        "null",
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


class StripBodyHeadersForBodylessStatusMiddleware:
    """Ensure 304/204 responses never carry Content-Length/Encoding or body."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        status_holder = {"status": None}

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                status = message.get("status", 200)
                status_holder["status"] = status
                if status in (304, 204):
                    headers = message.get("headers") or []
                    headers = [
                        (k, v)
                        for (k, v) in headers
                        if k.lower() not in (b"content-length", b"content-encoding")
                    ]
                    message["headers"] = headers
            elif message.get("type") == "http.response.body":
                if status_holder["status"] in (304, 204):
                    message["body"] = b""
                    message["more_body"] = False
            await send(message)

        await self.app(scope, receive, send_wrapper)


class ConnectionCloseOnShutdownMiddleware:
    """ASGI middleware that forces Connection: close during shutdown.

    This ensures keep-alive sockets do not linger when CTRL+C is pressed,
    making the server stop waiting for idle connections.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        app_state = scope.get("app").state if scope.get("app") is not None else None
        is_shutting_down = (
            getattr(app_state, "is_shutting_down", False) if app_state else False
        )

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                headers = message.get("headers") or []
                if is_shutting_down:
                    # Ensure Connection: close is set
                    headers = [
                        (k, v) for (k, v) in headers if k.lower() != b"connection"
                    ]
                    headers.append((b"connection", b"close"))
                    message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


class ShutdownGateASGIMiddleware:
    """ASGI middleware that returns 503 for SSE endpoints during shutdown.

    Uses raw ASGI interface to avoid BaseHTTPMiddleware streaming caveats.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        app_state = scope.get("app").state if scope.get("app") is not None else None
        is_shutting_down = (
            getattr(app_state, "is_shutting_down", False) if app_state else False
        )
        path = scope.get("path", "") or ""

        if is_shutting_down and path.startswith("/api/v1/sse/"):
            # Short-circuit with 503 and Connection: close
            headers = [
                (b"content-length", b"0"),
                (b"connection", b"close"),
                (b"retry-after", b"5"),
            ]
            await send(
                {"type": "http.response.start", "status": 503, "headers": headers}
            )
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return

        await self.app(scope, receive, send)


# Ensure connection close header is applied during shutdown
app.add_middleware(ConnectionCloseOnShutdownMiddleware)
# Add SSE shutdown gate as outermost
app.add_middleware(ShutdownGateASGIMiddleware)
# Ensure bodyless responses remain bodyless and without entity headers
app.add_middleware(StripBodyHeadersForBodylessStatusMiddleware)

# Include routers
app.include_router(status, prefix="/api/v1", tags=["status"])
app.include_router(indicators, prefix="/api/v1", tags=["indicators"])
app.include_router(jobs, prefix="/api/v1", tags=["jobs"])
app.include_router(results, prefix="/api/v1", tags=["results"])
app.include_router(settings_router, prefix="/api/v1", tags=["settings"])
app.include_router(sse, prefix="/api/v1/sse", tags=["sse"])
app.include_router(projects, prefix="/api/v1", tags=["projects"])
try:
    from ghsci.api.routes.projects import admin as admin_projects

    app.include_router(admin_projects, prefix="/api/v1")
except Exception:
    pass
app.include_router(tiles, prefix="/api/v1", tags=["tiles"])
app.include_router(geocoding_router, tags=["geocoding"])
from ghsci.api.routes.mvt import router as mvt_router
from ghsci.api.routes.vectors import router as vectors_router

app.include_router(vectors_router, prefix="/api/v1", tags=["vectors"])
app.include_router(mvt_router, prefix="/api/v1", tags=["mvt"])

# Unified exception handlers for consistent error responses
from ghsci.api.models import HTTP_STATUS_TO_ERROR_CODE


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """Handle HTTPException with ErrorResponse format."""
    # For statuses that must not include a response body, return empty body
    if exc.status_code in (304, 204, 205):
        # Preserve any headers provided on the exception (e.g., ETag, Cache-Control)
        headers = exc.headers or {}
        # Remove any content-type if present since there's no body
        headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
        return Response(status_code=exc.status_code, content=b"", headers=headers)

    code = HTTP_STATUS_TO_ERROR_CODE.get(exc.status_code, "ERROR")

    # Preserve detail string as-is
    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)

    error_response = {
        "code": code,
        "message": detail,
    }
    # Preserve any headers supplied with the HTTPException (e.g., WWW-Authenticate, Retry-After)
    return JSONResponse(
        status_code=exc.status_code, content=error_response, headers=exc.headers
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Handle Pydantic validation errors with structured error format."""
    errors = []
    try:
        for err in exc.errors():
            # Extract field name from location tuple
            loc_parts = [
                str(p) for p in err.get("loc", []) if p not in ("body", "root")
            ]
            field = ".".join(loc_parts) if loc_parts else "unknown"
            msg = err.get("msg", "Invalid value")
            errors.append({"field": field, "message": msg})
    except Exception:
        # If error parsing fails, provide generic response
        errors = []

    error_response = {
        "code": "VALIDATION_ERROR",
        "message": "Request validation failed",
    }
    if errors:
        error_response["errors"] = errors

    return JSONResponse(status_code=422, content=error_response)


@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    """Global exception handler for unhandled exceptions."""
    log = logging.getLogger(__name__)
    log.error(f"Unhandled exception: {type(exc).__name__}")
    log.error(f"Exception message: {str(exc)}")
    import traceback

    log.error(f"Traceback: {traceback.format_exc()}")

    error_response = {
        "code": "INTERNAL_ERROR",
        "message": "Internal server error - check logs for details",
    }
    return JSONResponse(status_code=500, content=error_response)


# Serve output directory as static rasters (HTTP range requests supported by Starlette)
# Note: Mount a placeholder during module initialization to avoid circular imports
# The actual output directory will be resolved during request handling
import tempfile
from pathlib import Path

placeholder_dir = Path(tempfile.gettempdir()) / "ghsci_placeholder_rasters"
placeholder_dir.mkdir(exist_ok=True)
app.mount(
    "/api/v1/static/rasters",
    StaticFiles(directory=placeholder_dir, html=False),
    name="rasters",
)

# TODO: Consider remounting with actual project output directory during lifespan startup
# if dynamic project-based static file serving is required


class StaticRasterCacheMiddleware:
    """ASGI middleware that injects Cache-Control for static raster responses.

    We implement this as raw ASGI middleware to avoid BaseHTTPMiddleware edge cases
    that can lead to "No response returned" when exceptions bubble or streams end early.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "") or ""
        should_consider = path.startswith("/api/v1/static/rasters/")

        if not should_consider:
            await self.app(scope, receive, send)
            return

        # Wrap send to inspect the response start and set headers if 200
        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                status = message.get("status", 200)
                if status == 200:
                    headers = message.get("headers") or []
                    # headers are list[tuple[bytes, bytes]] in ASGI
                    has_cache = any(k.lower() == b"cache-control" for k, _ in headers)
                    if not has_cache:
                        headers.append(
                            (b"cache-control", b"public, max-age=31536000, immutable")
                        )
                        message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


# Add long-lived caching for static rasters (clients/CDNs can cache aggressively)
app.add_middleware(StaticRasterCacheMiddleware)


@app.get("/")
async def root():
    """Root endpoint."""
    return {"message": "GHSCI API is running"}
