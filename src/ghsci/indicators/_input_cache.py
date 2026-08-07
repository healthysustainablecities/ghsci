"""Run-scoped, single-flight cache for canonical reads shared by indicators.

One indicator phase resolves the same projections over and over: the Turin
catalog declares sample_point features ×12 (103k rows each), population
observations ×18, the network sentinel ×13, grid-cell overlap fractions ×15,
and every ``grouped_by`` input re-reads the full containment edge list
(125k rows). Each duplicate load pays the query, the Pydantic/WKB
materialization, AND its serialization-lock hold time — blocking the three
sibling workers.

Safety model:
- Canonical rows (features / observations / relationships) are immutable for
  the whole indicator phase — loaders have finished and the phase writes only
  ``indicator_result`` tables — so any read keyed by its full query signature
  (including scenario) is phase-stable.
- Indicator-result reads are cached ONLY per result_set id: a succeeded set's
  rows never change. The *lookup* of which set is current
  (``find_current_succeeded_result_set``) is never cached — sets are created
  during the phase.
- Values are stored as immutable containers (tuples; ``MappingProxyType`` for
  dict payloads) so concurrent kernels cannot mutate a shared copy; a kernel
  that tries fails loudly instead of corrupting a sibling's input.

The cache lives for exactly one ``_dispatch_indicators`` and is cleared when
the phase ends. Hits/misses are attributed to the calling task's performance
recorder (``input_cache_hit`` / ``input_cache_miss`` counters).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from types import MappingProxyType
from typing import Any

from ghsci.performance import current_task_performance


def freeze(value: Any) -> Any:
    """Immutable view of a resolved payload: lists → tuples, dicts →
    read-only proxies. Row objects themselves are frozen Pydantic models."""
    if isinstance(value, list):
        return tuple(value)
    if isinstance(value, dict):
        return MappingProxyType(value)
    return value


class RunScopedInputCache:
    """Keyed single-flight memo: one loader flight per key, all callers share
    the landed immutable value."""

    def __init__(self) -> None:
        self._entries: dict[tuple[Any, ...], Any] = {}
        self._locks: dict[tuple[Any, ...], threading.Lock] = {}
        self._guard = threading.Lock()

    def get_or_load(self, key: tuple[Any, ...], load: Callable[[], Any]) -> Any:
        recorder = current_task_performance()
        with self._guard:
            if key in self._entries:
                if recorder is not None:
                    recorder.increment("input_cache_hit")
                return self._entries[key]
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            with self._guard:
                if key in self._entries:
                    if recorder is not None:
                        recorder.increment("input_cache_hit")
                    return self._entries[key]
            value = freeze(load())
            with self._guard:
                self._entries[key] = value
            if recorder is not None:
                recorder.increment("input_cache_miss")
            return value

    def clear(self) -> None:
        """Release the phase's shared payloads (called when dispatch ends)."""
        with self._guard:
            self._entries.clear()
            self._locks.clear()

    def __len__(self) -> int:
        with self._guard:
            return len(self._entries)


__all__ = ["RunScopedInputCache", "freeze"]
