"""Contract tests for the shared derived-artifact execution tier."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators.idl import IndicatorContext
from ghsci.performance import TaskPerformanceRecorder, bind_task_performance


@pytest.mark.unit
def test_artifact_cache_is_single_flight_under_concurrency() -> None:
    cache = RunScopedArtifactCache()
    entered = threading.Event()
    release = threading.Event()
    calls = 0

    def compute() -> object:
        nonlocal calls
        calls += 1
        entered.set()
        assert release.wait(timeout=2)
        return object()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(cache.get_or_compute, "routing", "sha", compute)
        assert entered.wait(timeout=2)
        second = pool.submit(cache.get_or_compute, "routing", "sha", compute)
        release.set()
        first_value = first.result(timeout=2)
        second_value = second.result(timeout=2)

    assert first_value is second_value
    assert calls == 1


@pytest.mark.unit
def test_artifact_cache_does_not_cache_exceptions() -> None:
    cache = RunScopedArtifactCache()
    calls = 0

    def compute() -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("cold build failed")
        return "ready"

    with pytest.raises(RuntimeError, match="cold build failed"):
        cache.get_or_compute("spatial", "key", compute)
    assert cache.get_or_compute("spatial", "key", compute) == "ready"
    assert calls == 2


@pytest.mark.unit
def test_artifact_cache_is_bounded_clearable_and_instrumented() -> None:
    cache = RunScopedArtifactCache(max_entries=2)
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        assert cache.get_or_compute("family", 1, lambda: "one") == "one"
        assert cache.get_or_compute("family", 1, lambda: "wrong") == "one"
        cache.get_or_compute("family", 2, lambda: "two")
        cache.get_or_compute("family", 3, lambda: "three")

    metrics = recorder.snapshot()
    assert len(cache) == 2
    assert metrics.counters["shared_artifact_hit"] == 1
    assert metrics.counters["shared_artifact_miss"] == 3
    assert metrics.counters["shared_artifact_hit_family"] == 1
    cache.clear()
    assert len(cache) == 0


@pytest.mark.unit
def test_execution_cache_is_not_part_of_context_json_schema() -> None:
    schema = IndicatorContext.model_json_schema()

    assert "shared_artifacts" not in schema["properties"]
