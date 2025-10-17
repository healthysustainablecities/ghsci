"""FastAPI server for GHSCI API."""

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from ghsci.api.routes import indicators, jobs, projects, results
from ghsci.api.routes import settings as settings_router
from ghsci.api.routes import sse, status, tiles
from ghsci.api.routes.geocoding import router as geocoding_router
from ghsci.api.services.job_runner import job_runner
from ghsci.settings import settings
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
    settings.user.ensure_directories()
    run_migrations(settings.core.db_url, settings.core.migrations_dir)
    run_migrations(settings.core.db_jobs_url, settings.core.migrations_dir)

    # Initialize example project on first launch (guarded by env)
    if os.getenv("GHSCI_INIT_EXAMPLE", "true").lower() in ("1", "true", "yes"):
        initialize_example_project()

    # Explicitly mark server as not shutting down on startup
    app.state.is_shutting_down = False

    # Start job runner before serving requests
    await job_runner.start()

    yield

    # Signal shutdown to short-circuit long-lived endpoints (e.g., SSE)
    app.state.is_shutting_down = True

    # Stop job runner (time-bounded)
    try:
        await _await_with_timeout(job_runner.stop(), "job-runner.stop", timeout=5.0)
    except Exception:
        # Best-effort: do not fail shutdown
        logging.getLogger(__name__).exception("shutdown: job-runner.stop fatal error")

    # Shutdown event bus/SSE (time-bounded) to clean up streaming subscribers
    try:
        from ghsci.api.services.event_bus import event_bus

        await _await_with_timeout(
            event_bus.shutdown(), "event-bus.shutdown", timeout=5.0
        )
    except Exception:
        logging.getLogger(__name__).exception(
            "shutdown: event-bus.shutdown fatal error"
        )

    # Shutdown executors (cancel futures, do not wait)
    try:
        try:
            from ghsci.api.services.job_executor import get_executor  # type: ignore
        except ImportError:
            # Accessor not provided; treat as no executor in use
            get_executor = lambda: None  # type: ignore

        exec_ = get_executor()  # type: ignore
        if exec_ is not None:
            start_ts = _log_shutdown_step_start("executor.shutdown")
            exec_.shutdown(wait=False, cancel_futures=True)
            _log_shutdown_step_end("executor.shutdown", start_ts)
    except Exception:
        logging.getLogger(__name__).exception("shutdown: executor.shutdown error")

    # Close DB connections/pools
    try:
        # Optional diagnostics before/after close
        stats_before = None
        try:
            from ghsci.spatial.storage.connection_manager import (
                get_stats,  # type: ignore
            )

            stats_before = get_stats()
            logging.getLogger(__name__).info(
                f"shutdown: db.stats before close: {stats_before}"
            )
        except Exception:
            # get_stats may not exist; continue
            pass

        from ghsci.spatial.storage.connection_manager import close_all_connections

        start_ts = _log_shutdown_step_start("db.close_all")
        close_all_connections()
        _log_shutdown_step_end("db.close_all", start_ts)

        try:
            if stats_before is not None and "open" in stats_before:
                from ghsci.spatial.storage.connection_manager import (
                    get_stats,  # type: ignore
                )

                stats_after = get_stats()
                logging.getLogger(__name__).info(
                    f"shutdown: db.stats after close: {stats_after}"
                )
        except Exception:
            pass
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
