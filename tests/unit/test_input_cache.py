"""Run-scoped input cache: single-flight, immutable payloads, parity.

The cache may only ever change HOW MANY times the backend is asked — never
what a resolver returns. These tests pin both properties plus the
mutation-safety contract (a kernel that mutates a shared payload must fail
loudly, not corrupt a sibling's input).
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from ghsci.indicators._input_cache import RunScopedInputCache, freeze
from ghsci.performance import TaskPerformanceRecorder, bind_task_performance

pytestmark = pytest.mark.unit


def test_concurrent_loads_of_one_key_collapse_to_a_single_flight() -> None:
    cache = RunScopedInputCache()
    loads = 0
    gate = threading.Barrier(4)
    results: list[Any] = []

    def load() -> list[int]:
        nonlocal loads
        loads += 1
        return [1, 2, 3]

    def worker() -> None:
        gate.wait()
        results.append(cache.get_or_load(("features", "sample_point"), load))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert loads == 1
    assert len(results) == 4
    assert all(r is results[0] for r in results), "callers must share one copy"


def test_payloads_are_frozen_and_mutation_fails_loudly() -> None:
    cache = RunScopedInputCache()
    rows = cache.get_or_load(("rows",), lambda: [1, 2])
    values = cache.get_or_load(("values",), lambda: {"a": 1.0})

    assert isinstance(rows, tuple)
    with pytest.raises(TypeError):
        values["b"] = 2.0  # type: ignore[index]
    # Scalars and None pass through untouched.
    assert freeze(None) is None
    assert freeze(42) == 42


def test_hits_and_misses_attribute_to_the_bound_task_recorder() -> None:
    cache = RunScopedInputCache()
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        cache.get_or_load(("k",), lambda: [1])
        cache.get_or_load(("k",), lambda: [2])
        cache.get_or_load(("other",), lambda: [3])
    counters = recorder.snapshot().counters
    assert counters["input_cache_miss"] == 2
    assert counters["input_cache_hit"] == 1


def test_clear_releases_entries() -> None:
    cache = RunScopedInputCache()
    cache.get_or_load(("k",), lambda: list(range(1000)))
    assert len(cache) == 1
    cache.clear()
    assert len(cache) == 0
    reloaded: list[int] = cache.get_or_load(("k",), lambda: [7])
    assert reloaded == (7,)


class _CountingBackend:
    """Counts repository reads behind the two hot resolver paths."""

    class _Feature:
        def __init__(self, counts: dict[str, int]) -> None:
            self._counts = counts

        def list_current_features(self, *, feature_type_slug: str, scenario_id):
            self._counts[f"features:{feature_type_slug}"] = (
                self._counts.get(f"features:{feature_type_slug}", 0) + 1
            )
            return []

        def list_current_feature_attribute(
            self, *, feature_type_slug: str, attribute_key: str, scenario_id
        ):
            self._counts[f"attr:{feature_type_slug}:{attribute_key}"] = (
                self._counts.get(f"attr:{feature_type_slug}:{attribute_key}", 0) + 1
            )
            return {}

    class _Observation:
        def __init__(self, counts: dict[str, int]) -> None:
            self._counts = counts

        def list_current_values(
            self,
            *,
            attribute_key: str,
            feature_type_slug: str,
            scenario_id,
            include_nulls: bool,
        ):
            self._counts[f"obs:{attribute_key}"] = (
                self._counts.get(f"obs:{attribute_key}", 0) + 1
            )
            return {"f1": 10.0}

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.feature = self._Feature(self.counts)
        self.observation = self._Observation(self.counts)


def test_resolver_queries_each_shared_projection_once() -> None:
    from ghsci.indicators._input_resolver import InputResolver
    from ghsci.indicators.idl import FeatureInput, ObservationInput

    class _Spec:
        slug = "fake"
        inputs = {
            "points": FeatureInput(feature_type_slug="sample_point"),
            "pop": ObservationInput(
                attribute_key="population_total",
                feature_type_slug="grid_cell",
                projection="values",
            ),
        }

    backend = _CountingBackend()
    cache = RunScopedInputCache()
    resolver = InputResolver(backend, registry=None, input_cache=cache)  # type: ignore[arg-type]

    first = resolver.resolve(_Spec(), scenario_id=None)  # type: ignore[arg-type]
    second = resolver.resolve(_Spec(), scenario_id=None)  # type: ignore[arg-type]

    assert backend.counts == {
        "features:sample_point": 1,
        "obs:population_total": 1,
    }
    # Parity: both resolutions see identical data (the same shared copy).
    assert first["points"].data is second["points"].data
    assert dict(first["pop"].data) == dict(second["pop"].data) == {"f1": 10.0}

    # Without a cache the same resolver hits the backend per call.
    uncached_backend = _CountingBackend()
    uncached = InputResolver(uncached_backend, registry=None)  # type: ignore[arg-type]
    uncached.resolve(_Spec(), scenario_id=None)  # type: ignore[arg-type]
    uncached.resolve(_Spec(), scenario_id=None)  # type: ignore[arg-type]
    assert uncached_backend.counts == {
        "features:sample_point": 2,
        "obs:population_total": 2,
    }
