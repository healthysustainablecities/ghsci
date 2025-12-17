"""Unified caching API.

Goal: one consistent, high-performance cache-aside implementation used across the app.

Design:
- L1: in-process memory cache (cachetools via ghsci.cache.engines.get_memory_cache)
- L2: persistent disk cache (diskcache via ghsci.cache.engines.get_disk_cache)
- Stampede prevention: cross-process lock implemented using diskcache's recipes (add-based lock)

Notes:
- This module depends only on CoreConfig/env (no user_config / no config.yaml loads).
- For large values, prefer codecs that store artifact pointers (COG/GeoParquet/GPKG) on disk.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Protocol, TypeVar

import diskcache  # type: ignore

from ghsci.cache import engines
from ghsci.cache.metrics import record_latency
from ghsci.settings.core_config import CoreConfig

logger = logging.getLogger(__name__)

T = TypeVar("T")

_lock_caches: dict[str, diskcache.Cache] = {}


class CacheCodec(Protocol[T]):
    """Codec for storing/loading values in the disk cache.

    - For small values, you can store the value directly.
    - For large values, store a pointer dict and write the heavy bytes to an artifact path.
    """

    def dump(self, value: T, *, artifact_dir: Path) -> Any:  # pragma: no cover
        ...

    def load(self, stored: Any) -> T:  # pragma: no cover
        ...


class IdentityCodec(CacheCodec[T]):
    def dump(self, value: T, *, artifact_dir: Path) -> Any:
        return value

    def load(self, stored: Any) -> T:
        return stored  # type: ignore[return-value]


def _default_lock_dir() -> Path:
    # Separate lock dbs so we can use eviction_policy='none' safely.
    return CoreConfig().cache.disk.dir / "_locks"


def _get_lock_cache(namespace: str) -> diskcache.Cache:
    """Get a dedicated lock cache with eviction_policy='none'.

    diskcache's Lock recipes assume lock keys are not evicted.
    Using a separate cache directory keeps this small and safe.
    """

    # Reuse lock cache instances (avoid repeated sqlite opens / file handle churn).
    cache = _lock_caches.get(namespace)
    if cache is not None:
        return cache

    lock_dir = _default_lock_dir() / namespace
    lock_dir.mkdir(parents=True, exist_ok=True)
    # eviction_policy='none' prevents lock keys being evicted.
    cache = diskcache.Cache(directory=str(lock_dir), eviction_policy="none")
    _lock_caches[namespace] = cache
    return cache


def _acquire_lock(
    *,
    lock_cache: diskcache.Cache,
    lock_key: str,
    lock_expire_s: float,
    lock_timeout_s: float,
) -> bool:
    """Acquire a cross-process lock with a bounded timeout.

    Uses diskcache's underlying primitive (cache.add(..., retry=True)) with a short sleep.
    """

    deadline = time.monotonic() + lock_timeout_s
    while True:
        added = lock_cache.add(lock_key, None, expire=lock_expire_s, retry=True)
        if added:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.001)


def _release_lock(*, lock_cache: diskcache.Cache, lock_key: str) -> None:
    try:
        lock_cache.delete(lock_key, retry=True)
    except Exception:
        # Best-effort cleanup.
        logger.debug("Failed to release lock key %s", lock_key, exc_info=True)


@dataclass
class NamespaceCache:
    namespace: str

    def _mem(self):
        return engines.get_memory_cache(self.namespace)

    def _disk(self):
        return engines.get_disk_cache(self.namespace)

    # --- maintenance helpers (allow callers to manage caches without importing engines) ---
    def clear_memory(self) -> None:
        self._mem().clear()

    def clear_disk(self) -> None:
        self._disk().clear()

    def peek_memory(self, key: str, default: Any = None) -> Any:
        return self._mem().peek(key, default=default)

    def set_memory(self, key: str, value: Any) -> None:
        self._mem().set(key, value)

    def memory_size(self) -> int:
        return len(self._mem())

    def _artifact_dir(self, key: str) -> Path:
        # Keep artifacts colocated with disk cache dir.
        return CoreConfig().cache.disk.dir / self.namespace / key

    def get_or_set(
        self,
        key: str,
        loader: Callable[[], T],
        *,
        codec: Optional[CacheCodec[T]] = None,
        mem: bool = True,
        disk: bool = True,
        ttl: Optional[int] = None,
        lock_timeout: Optional[float] = 300.0,
        force: bool = False,
        lock_expire: Optional[float] = None,
    ) -> T:
        """Get from cache or compute and store.

        Algorithm:
        - If not force and mem enabled: check memory, return on hit.
        - If not force and disk enabled: check disk, decode, promote to memory, return on hit.
        - Miss: acquire cross-process lock; recheck disk; compute; dump/store; promote.

        Args:
            key: Deterministic cache key (use ghsci.cache.keys.build_key)
            loader: Callable that performs the expensive computation
            codec: Optional codec. If None, stores raw values in disk cache.
            mem: Enable memory cache
            disk: Enable disk cache
            ttl: Optional disk TTL in seconds
            lock_timeout: Max seconds to wait for the lock on miss (None means no lock)
            force: Skip caches and recompute
            lock_expire: Lock key TTL in seconds (defaults to max(lock_timeout, 30))
        """

        codec = codec or IdentityCodec()
        started = time.monotonic()

        if not force and mem:
            hit = self._mem().peek(key, default=None)
            if hit is not None:
                record_latency(self.namespace, (time.monotonic() - started) * 1000.0)
                return hit  # type: ignore[return-value]

        if not force and disk:
            stored = self._disk().peek(key, default=None)
            if stored is not None:
                try:
                    value = codec.load(stored)
                except Exception as e:
                    # Corrupted/invalid entry: treat as miss.
                    logger.warning(
                        "[%s] Failed to decode cached value for %s: %s",
                        self.namespace,
                        key,
                        e,
                    )
                    stored = None
                else:
                    if mem:
                        try:
                            self._mem().set(key, value)
                        except Exception:
                            logger.debug(
                                "[%s] Failed to promote to memory",
                                self.namespace,
                                exc_info=True,
                            )
                    record_latency(
                        self.namespace, (time.monotonic() - started) * 1000.0
                    )
                    return value

        # Cache miss path
        lock_cache = _get_lock_cache(self.namespace)
        lock_key = f"lock:{self.namespace}:{key}"
        lock_timeout_s = float(lock_timeout) if lock_timeout is not None else 0.0
        lock_expire_s = (
            float(lock_expire) if lock_expire is not None else max(lock_timeout_s, 30.0)
        )

        acquired = True
        if lock_timeout is not None and disk:
            acquired = _acquire_lock(
                lock_cache=lock_cache,
                lock_key=lock_key,
                lock_expire_s=lock_expire_s,
                lock_timeout_s=lock_timeout_s,
            )

        try:
            # After acquiring the lock, re-check disk (another process may have filled it).
            if acquired and not force and disk:
                stored2 = self._disk().peek(key, default=None)
                if stored2 is not None:
                    value2 = codec.load(stored2)
                    if mem:
                        self._mem().set(key, value2)
                    record_latency(
                        self.namespace, (time.monotonic() - started) * 1000.0
                    )
                    return value2

            # Compute
            value = loader()

            if disk:
                artifact_dir = self._artifact_dir(key)
                try:
                    stored_val = codec.dump(value, artifact_dir=artifact_dir)
                    self._disk().set(key, stored_val, ttl_seconds=ttl)
                except Exception:
                    logger.warning(
                        "[%s] Failed to store disk cache for %s",
                        self.namespace,
                        key,
                        exc_info=True,
                    )

            if mem:
                try:
                    self._mem().set(key, value)
                except Exception:
                    logger.debug(
                        "[%s] Failed to store memory cache for %s",
                        self.namespace,
                        key,
                        exc_info=True,
                    )

            record_latency(self.namespace, (time.monotonic() - started) * 1000.0)
            return value
        finally:
            if acquired and lock_timeout is not None and disk:
                _release_lock(lock_cache=lock_cache, lock_key=lock_key)


def get_namespace_cache(namespace: str) -> NamespaceCache:
    return NamespaceCache(namespace=namespace)
