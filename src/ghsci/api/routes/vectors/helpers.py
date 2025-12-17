"""Common helper functions for vector tile processing.

This module contains shared utility functions used across the vector tile API
to reduce code duplication and improve maintainability.
"""

import hashlib
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request

import ghsci.settings as settings_mod

logger = logging.getLogger(__name__)


def resolve_crs_parameter(crs: str, target_crs: Optional[str]) -> str:
    """Resolve CRS parameter, handling deprecated target_crs alias."""
    return target_crs or crs


def generate_cache_key(path: Path, *components: Any) -> str:
    """Generate cache key from path and additional components."""
    file_stat = path.stat()
    key_parts = [str(path), str(file_stat.st_mtime_ns), str(file_stat.st_size)]
    key_parts.extend(str(c) for c in components)
    return "|".join(key_parts)


def generate_etag(cache_key: str) -> str:
    """Generate ETag from cache key."""
    return hashlib.md5(cache_key.encode()).hexdigest()


def create_cache_headers(etag: str, cache_ttl: Optional[int] = None) -> Dict[str, str]:
    """Create standard cache headers."""
    if cache_ttl is None:
        cache_ttl = getattr(
            settings_mod.get_settings().core, "vector_tile_ttl_seconds", 300
        )

    return {
        "ETag": f'"{etag}"',
        "Cache-Control": f"public, max-age={cache_ttl}, must-revalidate",
    }


def create_tile_headers(etag: str, cache_ttl: Optional[int] = None) -> Dict[str, str]:
    """Create headers for tile responses."""
    headers = create_cache_headers(etag, cache_ttl)
    headers["Content-Type"] = "application/vnd.mapbox-vector-tile"
    # Help shared caches choose the right compressed variant
    headers["Vary"] = "Accept-Encoding"
    return headers


def create_geojson_headers(etag: str) -> Dict[str, str]:
    """Create headers for GeoJSON responses."""
    return create_cache_headers(etag, 300)


def create_bounds_headers(etag: str) -> Dict[str, str]:
    """Create headers for bounds responses."""
    return create_cache_headers(etag, 300)


def handle_service_error(error: Exception, operation: str, **context: Any) -> None:
    """Handle service-level errors with consistent logging and HTTP exceptions."""
    context_str = ", ".join(f"{k}={v}" for k, v in context.items())
    logger.exception(f"Failed to {operation}: {error}. Context: {context_str}")
    raise HTTPException(status_code=400, detail=f"Failed to {operation}: {error}")


def get_configured_thread_pool_executor():
    """Get configured thread pool executor for async operations.

    Uses a singleton pattern to prevent resource waste from multiple
    ThreadPoolExecutor instances across different service instances.
    """
    from concurrent.futures import ThreadPoolExecutor

    # Use a singleton pattern to share the executor across all instances
    if not hasattr(get_configured_thread_pool_executor, "_executor"):
        max_workers = getattr(
            settings_mod.get_settings().core, "vector_tile_max_workers", 4
        )
        get_configured_thread_pool_executor._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="vector-tile"
        )

    return get_configured_thread_pool_executor._executor


def should_bypass_cache(request: Request, no_cache: bool = False) -> bool:
    """Determine if cache should be bypassed based on request headers and parameter.

    Checks for cache bypass indicators in:
    - Query parameter: no_cache
    - Cache-Control header: no-cache, no-store, max-age=0
    - Pragma header: no-cache
    - Custom headers: X-No-Cache, X-Bypass-Cache

    Args:
        request: FastAPI Request object
        no_cache: Query parameter value for no_cache

    Returns:
        True if cache should be bypassed, False otherwise
    """
    if no_cache:
        return True

    # Check Cache-Control header
    cc = (request.headers.get("cache-control") or "").lower()
    if any(s in cc for s in ("no-cache", "no-store", "max-age=0")):
        return True

    # Check Pragma header
    pragma = (request.headers.get("pragma") or "").lower()
    if "no-cache" in pragma:
        return True

    # Check custom bypass headers
    bypass_header = (
        request.headers.get("x-no-cache") or request.headers.get("x-bypass-cache") or ""
    ).lower()
    if bypass_header in ("1", "true", "yes"):
        return True

    return False
