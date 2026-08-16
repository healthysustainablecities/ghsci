"""Run-scoped cache for expensive derived artifacts shared by indicators.

Canonical database reads belong to :mod:`ghsci.indicators._input_cache`.
This cache is the next execution tier: immutable structures derived from those
inputs (routing indexes, spatial clusters, factorisations, raster windows, or
shared family outputs). It gives every indicator family the same guarantees:
content-addressed keys, single-flight computation, bounded retention,
deterministic release, standard telemetry, and no caching of exceptions.

Values are shared by reference and therefore MUST be immutable, or copied by
the consumer before mutation. A generic deep copy would defeat the purpose for
city-scale NumPy and graph structures.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Hashable
from typing import TypeVar, cast

from ghsci.performance import (
    TaskPerformanceRecorder,
    current_task_performance,
    task_performance_phase,
)

_T = TypeVar("_T")
_MISSING = object()


class RunScopedArtifactCache:
    """Bounded, namespace-aware, single-flight cache for one indicator phase."""

    def __init__(self, *, max_entries: int = 32) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._max_entries = max_entries
        self._entries: dict[tuple[str, Hashable], object] = {}
        self._locks: dict[tuple[str, Hashable], threading.Lock] = {}
        self._guard = threading.Lock()

    def get_or_compute(
        self,
        namespace: str,
        key: Hashable,
        compute: Callable[[], _T],
    ) -> _T:
        """Return a shared artifact, computing it once on a cold key."""
        if not namespace or "." in namespace:
            raise ValueError("artifact-cache namespace must be non-empty and dot-free")
        cache_key = (namespace, key)
        recorder = current_task_performance()
        with self._guard:
            cached = self._entries.get(cache_key, _MISSING)
            if cached is not _MISSING:
                self._record(recorder, "hit", namespace)
                return cast("_T", cached)
            lock = self._locks.setdefault(cache_key, threading.Lock())

        with task_performance_phase(f"kernel.shared.{namespace}.wait"):
            lock.acquire()
        try:
            with self._guard:
                cached = self._entries.get(cache_key, _MISSING)
                if cached is not _MISSING:
                    self._record(recorder, "hit", namespace)
                    return cast("_T", cached)
            self._record(recorder, "miss", namespace)
            with task_performance_phase(f"kernel.shared.{namespace}.compute"):
                value = compute()
            with self._guard:
                if len(self._entries) >= self._max_entries:
                    oldest = next(iter(self._entries))
                    self._entries.pop(oldest)
                    self._locks.pop(oldest, None)
                self._entries[cache_key] = value
            return value
        finally:
            lock.release()

    @staticmethod
    def _record(
        recorder: TaskPerformanceRecorder | None,
        outcome: str,
        namespace: str,
    ) -> None:
        if recorder is None:
            return
        recorder.increment(f"shared_artifact_{outcome}")
        recorder.increment(f"shared_artifact_{outcome}_{namespace}")

    def clear(self) -> None:
        """Release all phase-owned references after in-flight tasks finish."""
        with self._guard:
            self._entries.clear()
            self._locks.clear()

    def __len__(self) -> int:
        with self._guard:
            return len(self._entries)


__all__ = ["RunScopedArtifactCache"]
