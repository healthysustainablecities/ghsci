"""Cache decorators for function result caching."""

import hashlib
import json
import logging
from functools import wraps
from typing import Any, Callable, Optional

try:
    import xxhash
except ImportError:
    xxhash = None  # type: ignore

from ghsci.cache.keys import _canonicalize_value, build_key
from ghsci.cache.unified import get_namespace_cache

logger = logging.getLogger(__name__)


def _hash_args(*args: Any, **kwargs: Any) -> str:
    """Hash function arguments for cache key generation.

    Uses xxhash if available (faster), otherwise falls back to SHA256.
    This matches the approach used in keys.py for consistency.
    """
    # Canonicalize args and kwargs for deterministic hashing
    canonical_args = _canonicalize_value(list(args))
    canonical_kwargs = (
        _canonicalize_value(dict(sorted(kwargs.items()))) if kwargs else {}
    )
    canonical = {"args": canonical_args, "kwargs": canonical_kwargs}
    json_str = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    data = json_str.encode("utf-8")

    if xxhash is not None:
        # Use xxhash for faster hashing (consistent with keys.py)
        return xxhash.xxh64(data).hexdigest()
    else:
        # Fallback to SHA256 (not MD5) for better security
        return hashlib.sha256(data).hexdigest()


def cache_result(
    backend: str = "disk",
    namespace: str = "default",
    ttl: Optional[int] = None,
    version: str = "1",
) -> Callable[[Callable], Callable]:
    """Decorator to cache function results.

    Args:
        backend: 'memory', 'disk', or 'artifact'
        namespace: Cache namespace
        ttl: Time-to-live in seconds (None = no expiry)
        version: Version string for cache invalidation

    Returns:
        Decorator function

    Example:
        @cache_result(backend="disk", namespace="indicators", version="1")
        def compute_indicator(layers, params):
            # expensive computation
            return result
    """

    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            # Generate cache key from function name and arguments
            arg_hash = _hash_args(*args, **kwargs)
            cache_key = build_key(
                domain=namespace,
                params={"func": func.__name__, "arg_hash": arg_hash},
                version=version,
            )
            cache = get_namespace_cache(namespace)
            mem = backend == "memory"
            disk = backend in ("disk", "artifact")
            if not (mem or disk):
                raise ValueError(f"Unknown backend: {backend}")

            return cache.get_or_set(
                cache_key,
                lambda: func(*args, **kwargs),
                codec=None,
                mem=mem,
                disk=disk,
                ttl=ttl,
                lock_timeout=300.0 if disk else None,
                force=False,
            )

        return wrapper

    return decorator
