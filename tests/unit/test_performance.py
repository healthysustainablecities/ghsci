"""Task performance telemetry is deterministic, isolated and versioned."""

from __future__ import annotations

import duckdb  # noqa: TID251 - storage-wrapper unit test
import pytest

from ghsci.performance import (
    TaskPerformanceMetrics,
    TaskPerformanceRecorder,
    bind_task_performance,
)
from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection

pytestmark = pytest.mark.unit


class _Clock:
    def __init__(self) -> None:
        self.now = 10.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_recorder_builds_a_deterministic_snapshot() -> None:
    clock = _Clock()
    recorder = TaskPerformanceRecorder(clock=clock)
    with recorder.phase("resolve"):
        clock.advance(1.25)
    recorder.record_db(wait_seconds=0.2, execute_seconds=0.4)
    recorder.increment("rows", 12)
    clock.advance(0.75)

    assert recorder.snapshot() == TaskPerformanceMetrics(
        wall_seconds=2.0,
        phases={"resolve": 1.25},
        db_wait_seconds=0.2,
        db_execute_seconds=0.4,
        db_statement_count=1,
        counters={"rows": 12},
    )


def test_duckdb_statements_are_attributed_only_inside_bound_task() -> None:
    con = ThreadSafeConnection(duckdb.connect(":memory:"))
    recorder = TaskPerformanceRecorder()
    try:
        con.execute("SELECT 1")
        with bind_task_performance(recorder):
            assert con.execute("SELECT 42").fetchone() == (42,)
        con.execute("SELECT 2")
    finally:
        con.close()

    metrics = recorder.snapshot()
    assert metrics.db_statement_count == 1
    assert metrics.db_wait_seconds >= 0
    assert metrics.db_execute_seconds >= 0


def test_schema_v1_payloads_still_parse() -> None:
    """Rows persisted before the v2 memory field must keep loading."""
    parsed = TaskPerformanceMetrics.model_validate(
        {
            "schema_version": 1,
            "wall_seconds": 3.0,
            "phases": {"prepare_inputs": 1.0},
            "counters": {"features": 5},
        }
    )
    assert parsed.schema_version == 1
    assert parsed.memory == {}


def test_phase_total_reads_accumulated_seconds() -> None:
    clock = _Clock()
    recorder = TaskPerformanceRecorder(clock=clock)
    assert recorder.phase_total("fetch_raw") == 0.0
    with recorder.phase("fetch_raw"):
        clock.advance(2.0)
    with recorder.phase("fetch_raw"):
        clock.advance(0.5)
    assert recorder.phase_total("fetch_raw") == 2.5


def test_memory_sampling_is_opt_in() -> None:
    clock = _Clock()
    silent = TaskPerformanceRecorder(clock=clock)
    assert silent.snapshot().memory == {}

    sampled = TaskPerformanceRecorder(clock=clock)
    sampled.sample_memory("start")
    memory = sampled.snapshot().memory
    assert memory["rss_start_bytes"] > 0
    assert memory["rss_end_bytes"] > 0
    assert memory["ru_maxrss_bytes"] >= memory["rss_end_bytes"] // 2
