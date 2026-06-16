"""Thin glue over `cachelib` — the application's server-side cache layer.

We deliberately do **not** hand-roll a cache engine. `cachelib` (Pallets,
extracted from Werkzeug) already provides a uniform API over multiple backends
(in-memory `SimpleCache`, persistent `FileSystemCache`, and — not used in v1 —
Redis/Memcached). This module is the only custom code: a ~namespace→backend
factory driven by `CacheSettings`, plus a **fail-open** wrapper so a cache fault
never breaks a request.

Design + operational notes live in `docs/architecture/CACHING.md`.

Usage::

    cache = get_cache("geocoding", deployment)
    hit = cache.get(key)            # None on miss OR on any backend error
    cache.set(key, value)           # uses the namespace's default TTL

Persistence: `FileSystemCache` writes one pickled file per key under
`<cache.dir>/<namespace>/` — plain files on disk, **not** the project DuckDB.
The directory is disposable (safe to delete); entries expire by TTL and are
LRU-pruned at `threshold`.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from cachelib import FileSystemCache, NullCache, SimpleCache

if TYPE_CHECKING:
    from ghsci.settings.deployment import CacheNamespacePolicy, DeploymentConfig

_LOG = logging.getLogger("ghsci.caching")


class Cache(Protocol):
    """The slice of the `cachelib` API the app relies on (get + set). Cache
    busting is operational — delete the cache dir or bump a key version — so
    no programmatic delete/clear is exposed; add it if a use case appears."""

    def get(self, key: str) -> Any | None: ...
    # cachelib backends return ``bool | None`` from ``set``; match it so the
    # concrete backends satisfy this Protocol.
    def set(self, key: str, value: Any, timeout: int | None = None) -> bool | None: ...


class _FailOpen:
    """Wrap a `cachelib` backend so any backend error (disk full, corrupt
    file, permissions) degrades to a miss / no-op instead of raising into the
    request path. A cache is an optimization, never a hard dependency."""

    def __init__(self, backend: Cache, namespace: str) -> None:
        self._backend = backend
        self._namespace = namespace

    def get(self, key: str) -> Any | None:
        try:
            return self._backend.get(key)
        except Exception:  # noqa: BLE001 — fail-open is the whole point
            _LOG.warning("cache get failed (%s)", self._namespace, exc_info=True)
            return None

    def set(self, key: str, value: Any, timeout: int | None = None) -> bool:
        try:
            return bool(self._backend.set(key, value, timeout=timeout))
        except Exception:  # noqa: BLE001
            _LOG.warning("cache set failed (%s)", self._namespace, exc_info=True)
            return False


def _backend_for(policy: CacheNamespacePolicy, directory: Path) -> Cache:
    if policy.backend == "file":
        directory.mkdir(parents=True, exist_ok=True)
        return FileSystemCache(
            str(directory),
            threshold=policy.threshold,
            default_timeout=policy.ttl_s,
        )
    return SimpleCache(threshold=policy.threshold, default_timeout=policy.ttl_s)


def get_cache(namespace: str, deployment: DeploymentConfig | None = None) -> Cache:
    """Return a fail-open, namespaced cache configured per `CacheSettings`.

    - No `deployment` bound (e.g. tests) or `cache.enabled is False` → a
      `NullCache` (every get is a miss; sets are no-ops), so caching never
      leaks into test runs or a debugging session that disabled it.
    - Otherwise the namespace's configured backend (`file` → persistent under
      `cache.dir/<namespace>/`, `memory` → in-process).
    """
    if deployment is None:
        return _FailOpen(NullCache(), namespace)
    cache_cfg = deployment.cache
    if not cache_cfg.enabled:
        return _FailOpen(NullCache(), namespace)
    policy = cache_cfg.policy_for(namespace)
    # dir_for is the single source for per-namespace file-cache paths.
    return _FailOpen(_backend_for(policy, cache_cfg.dir_for(namespace)), namespace)


__all__ = ["Cache", "get_cache"]
