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
  rows never change. The *lookup* of which set an upstream input binds to
  (``bound_upstream_result_set``) is never cached — sets are created during
  the phase.
- Values are stored as immutable containers (tuples; dict-compatible ``FrozenDict`` for
  dict payloads) so concurrent kernels cannot mutate a shared copy; a kernel
  that tries fails loudly instead of corrupting a sibling's input.

The cache lives for exactly one ``_dispatch_indicators`` and is cleared when
the phase ends. Hits/misses are attributed to the calling task's performance
recorder (``input_cache_hit`` / ``input_cache_miss`` counters).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from typing import Any, cast
from uuid import UUID

import numpy as np
from pydantic import BaseModel

from ghsci.performance import current_task_performance
from ghsci.storage.interfaces.feature import PointFeatures


class FrozenDict(dict[str, Any]):
    """A dict that refuses mutation but IS a dict.

    ``types.MappingProxyType`` is NOT a ``dict`` subclass, and downstream code
    legitimately branches on ``isinstance(value, dict)`` — the input
    fingerprint's values-projection branch above all. Wrapping resolver
    payloads in a proxy silently rerouted them into the row-lineage branch,
    which iterated the dict's KEYS as rows ('UUID' object has no attribute
    'value_numeric'). A dict subclass keeps every isinstance/json.dumps/.get
    behaviour while making writes fail loudly."""

    def _refuse(self, *args: Any, **kwargs: Any) -> Any:
        raise TypeError(
            "this resolved input is shared across indicators and is read-only"
        )

    __setitem__ = _refuse
    __delitem__ = _refuse
    clear = _refuse
    pop = _refuse
    popitem = _refuse
    setdefault = _refuse
    update = _refuse
    __ior__ = _refuse


def freeze(value: Any) -> Any:
    """Protect supported payloads once, at the phase-cache sharing boundary.

    Preserve row/projection types and dict compatibility; freezing only the
    outer container would leave nested JSON and point columns writable.
    """
    if value is None or isinstance(value, (str, int, float, UUID)):
        return value
    if isinstance(value, dict):
        return FrozenDict({k: freeze(v) for k, v in value.items()})
    if isinstance(value, tuple) and hasattr(value, "_fields"):
        # Compact spatial/relationship projections are named tuples. Do not
        # erase their attribute API when traversing an outer list/tuple.
        updates = {
            name: freeze(v)
            for name, v in zip(value._fields, value, strict=True)
            if isinstance(v, dict | list | tuple | set | np.ndarray)
        }
        return cast(Any, value)._replace(**updates) if updates else value
    if isinstance(value, list | tuple):
        return tuple(freeze(v) for v in value)
    if isinstance(value, set):
        return frozenset(value)
    if isinstance(value, np.ndarray):
        value.flags.writeable = False
        return value
    if isinstance(value, PointFeatures):
        return replace(
            value,
            ids=tuple(value.ids),
            ingestion_run_ids=tuple(value.ingestion_run_ids),
            x=freeze(value.x),
            y=freeze(value.y),
            attributes=freeze(value.attributes),
        )
    if isinstance(value, BaseModel):
        updates = {
            k: freeze(v)
            for k, v in value.__dict__.items()
            if isinstance(v, dict | list | set | np.ndarray)
        }
        return value.model_copy(update=updates) if updates else value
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


__all__ = ["FrozenDict", "RunScopedInputCache", "freeze"]
