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

One exception: `map_tiles` persists to a single SQLite database instead,
opened with `ghsci.storage.sqlite.tile_cache.open_map_tile_cache`.
`FileSystemCache` prunes inside `set` by listing and opening every entry once
it is full, which at the tile cache's size and write rate stalled the event
loop; the store evicts within one short transaction, under a byte budget as
well as the entry cap. It is opened there, not here: the indicator code reaches
this module through the region loader, every module it reaches is part of
every indicator's code identity, and the tile store moves no result.
"""

from __future__ import annotations

import logging
from functools import lru_cache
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

    def close(self) -> None:
        """Release what the backend holds open, if anything: the tile store's
        connections. cachelib's backends hold nothing."""
        close = getattr(self._backend, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                _LOG.warning("cache close failed (%s)", self._namespace, exc_info=True)


@lru_cache(maxsize=32)
def _file_backend(directory: str, threshold: int, ttl_s: int) -> Cache:
    """One `FileSystemCache` per configured directory, for the process's life.

    Constructing one is NOT cheap: `cachelib` seeds its file count with
    `len(list(self._list_dir()))` — an `os.listdir` of the whole cache
    directory, whose own source comments that it "can slow initialisation
    massively". `region_preview` resolves its cache per request against a
    namespace bounded at 2048 entries, so rebuilding meant re-enumerating the
    directory on every preview, at a cost that grew as the cache filled.

    Keyed on the values that determine the backend rather than on the
    `DeploymentConfig` object, which is a Pydantic model and unhashable.

    After a `clear_downloads` or factory reset empties the directory the cached
    instance holds a stale file count. That is self-correcting: an over-count
    trips `_over_threshold`, and `_prune` re-syncs the count.
    """
    Path(directory).mkdir(parents=True, exist_ok=True)
    return FileSystemCache(directory, threshold=threshold, default_timeout=ttl_s)


def _backend_for(policy: CacheNamespacePolicy, directory: Path) -> Cache:
    if policy.backend == "file":
        return _file_backend(str(directory), policy.threshold, policy.ttl_s)
    # Memory backends are deliberately NOT memoized. A `SimpleCache` holds its
    # entries in the instance, so sharing one would make an unconfigured
    # namespace start persisting across calls — a real semantic change, pinned
    # by `test_memory_namespace_does_not_touch_disk`. They are also free to
    # build, so there is nothing to win.
    return SimpleCache(threshold=policy.threshold, default_timeout=policy.ttl_s)


def get_cache(namespace: str, deployment: DeploymentConfig | None = None) -> Cache:
    """Return a fail-open, namespaced cache configured per `CacheSettings`.

    - No `deployment` bound (e.g. tests) or `cache.enabled is False` → a
      `NullCache` (every get is a miss; sets are no-ops), so caching never
      leaks into test runs or a debugging session that disabled it.
    - Otherwise the namespace's configured backend (`file` → persistent under
      `cache.dir/<namespace>/`, `memory` → in-process). `map_tiles`'s `file`
      backend is the SQLite tile store, which `open_map_tile_cache` opens;
      asking here for it is a `ValueError`.
    """
    if deployment is None:
        return _FailOpen(NullCache(), namespace)
    cache_cfg = deployment.cache
    if not cache_cfg.enabled:
        return _FailOpen(NullCache(), namespace)
    # dir_for is the single source for per-namespace file-cache paths.
    directory = cache_cfg.dir_for(namespace)
    if namespace == "map_tiles" and cache_cfg.map_tiles.backend == "file":
        raise ValueError(
            "the map_tiles store is opened with "
            "ghsci.storage.sqlite.tile_cache.open_map_tile_cache"
        )
    return _FailOpen(
        _backend_for(cache_cfg.policy_for(namespace), directory), namespace
    )


def fail_open(backend: Cache, namespace: str) -> Cache:
    """``backend`` behind the fail-open wrapper ``get_cache`` puts on every
    namespace, for a store opened elsewhere (the map tiles')."""
    return _FailOpen(backend, namespace)


__all__ = ["Cache", "fail_open", "get_cache"]
