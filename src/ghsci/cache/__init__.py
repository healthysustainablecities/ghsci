"""GHSCI unified caching system.

Public API exports for the new caching system.
"""

from ghsci.cache.decorators import cache_result
from ghsci.cache.health import health
from ghsci.cache.keys import (
    build_etag,
    build_etag_from_full_hash,
    build_key,
    build_key_with_full_hash,
)
from ghsci.cache.metrics import get_cache_metrics, reset_cache_metrics
from ghsci.cache.unified import NamespaceCache, get_namespace_cache

__all__ = [
    # Preferred API (enforces unified caching + cross-process locking)
    "get_namespace_cache",
    "NamespaceCache",
    "build_key",
    "build_etag",
    "build_key_with_full_hash",
    "build_etag_from_full_hash",
    "cache_result",
    "get_cache_metrics",
    "reset_cache_metrics",
    "health",
]
