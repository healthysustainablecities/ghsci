"""Whole indicator phase, using the production scheduler and worker event adapter.

Each case runs once on fresh canonical data. Repeat pytest in fresh processes
for independent trials. Reuse is a second run with new phase caches, not a
second call on a warmed IndicatorWorker. Seed/export verification is untimed.
"""

from __future__ import annotations

import hashlib
import inspect
import os
import platform
import subprocess
import threading
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any
from uuid import uuid4

import psutil
import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators._input_fingerprint import indicator_code_version
from ghsci.indicators.planner import catalog_execution_order
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.worker_adapters import WorkerGlobalBackend
from ghsci.orchestration.worker_ipc import TaskComplete, TasksPlanned
from ghsci.storage.interfaces.run import RunRow
from ghsci.testing import synthetic
from tests._support.indicator_results import stored_values


def run_phase(
    seeded: tuple[Any, ...], scratch: Path, *, workers: int, methodology: str
) -> tuple[Any, list[Any]]:
    """Execute exactly the real indicator scheduling, computation and publication."""
    _, pb, project_id, snapshot_id, _ = seeded
    events: list[Any] = []
    run = RunRow(
        id=uuid4(),
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        kind="indicator_computation",
        status="pending",
        created_by="benchmark",
        code_version="benchmark",
        created_at=datetime.now(UTC),
    )
    orchestrator = Orchestrator(
        global_backend=WorkerGlobalBackend(run_row=run, emit=events.append),
        project_backend=pb,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        scratch_dir=scratch,
        code_version="benchmark",
        loader_classes=[],
        indicator_slugs=list(catalog_execution_order()),
        indicator_max_workers=workers,
        methodology=methodology,
        sources={},
    )
    orchestrator.prepare(run_row=run)
    return orchestrator.dispatch(), events


def completed_tasks(events: list[Any]) -> dict[str, Any]:
    names = {
        task.id: task.node_ref
        for event in events
        if isinstance(event, TasksPlanned)
        for task in event.tasks
    }
    return {
        names[event.task_id]: event
        for event in events
        if isinstance(event, TaskComplete)
    }


@pytest.mark.parametrize("cache_state", ["first_execution", "result_reuse"])
def test_indicator_pipeline(
    pipeline_project_backend: tuple[Any, ...],
    benchmark_backend: str,
    benchmark: Any,
    tmp_path: Path,
    cache_state: str,
) -> None:
    seeded = pipeline_project_backend
    workers = int(os.environ.get("GHSCI_BENCH_WORKERS", "1"))
    if workers < 1:
        pytest.fail("GHSCI_BENCH_WORKERS must be positive")
    methodology = os.environ.get("GHSCI_BENCH_METHODOLOGY", "legacy_v0")
    previous: dict[str, Any] = {}
    if cache_state == "result_reuse":
        warm_run, warm_events = run_phase(
            seeded, tmp_path / "warm", workers=workers, methodology=methodology
        )
        assert warm_run.status == "succeeded"
        previous = completed_tasks(warm_events)
        assert all(task.status == "succeeded" for task in previous.values())

    # A sampled peak, not tracemalloc or a misleading process-lifetime maximum.
    # This scope has no tile/report subprocesses. PostgreSQL lives separately.
    process = psutil.Process()
    rss_start = process.memory_info().rss
    samples = [rss_start]
    stop = threading.Event()

    def sample() -> None:
        while not stop.wait(0.01):
            samples.append(process.memory_info().rss)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        run, events = benchmark.pedantic(
            lambda: run_phase(
                seeded,
                tmp_path / "measured",
                workers=workers,
                methodology=methodology,
            ),
            rounds=1,
            iterations=1,
        )
    finally:
        samples.append(process.memory_info().rss)
        stop.set()
        sampler.join()
    tasks = completed_tasks(events)
    assert run.status == "succeeded", run
    assert len(tasks) == len(catalog_execution_order())
    assert all(t.status == "succeeded" for t in tasks.values()), tasks
    if previous:
        assert {s: t.indicator_result_set_id for s, t in tasks.items()} == {
            s: t.indicator_result_set_id for s, t in previous.items()
        }
        assert all(
            t.performance_json is not None
            and "kernel" not in t.performance_json.phases
            and "resolve_inputs" not in t.performance_json.phases
            for t in tasks.values()
        ), "result reuse unexpectedly executed kernels or resolved full inputs"

    backend, pb, _, _, counts = seeded
    logical_counts = {}
    for slug, task in tasks.items():
        result = pb.indicator_result.get_result_set(task.indicator_result_set_id)
        count = (result.lineage_json or {}).get("ephemeral_row_count")
        if count is None:
            count = len(stored_values(pb, result))
        logical_counts[slug] = count

    server = None
    if benchmark_backend == "postgres":
        with backend._connections.connection() as conn:
            server = conn.execute(
                "SELECT version(), postgis_lib_version(), "
                "current_setting('work_mem'), current_setting('max_parallel_workers_per_gather')"
            ).fetchone()
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    benchmark.extra_info.update(
        backend=benchmark_backend,
        execution_scope="production_indicator_orchestrator_without_serving_files",
        cache_state=cache_state,
        database_cache_state="uncontrolled_no_server_restart",
        methodology=methodology,
        indicator_workers=workers,
        revision=revision,
        computation_identity={
            s.slug: indicator_code_version(s) for s in indicator_registry.all_specs()
        },
        harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        python=platform.python_version(),
        platform=platform.platform(),
        versions={
            name: version(name)
            for name in (
                "numpy",
                "pyarrow",
                "duckdb",
                *(("psycopg",) if benchmark_backend == "postgres" else ()),
            )
        },
        postgres=server,
        postgres_memory="not_measured_separate_server",
        fixture=counts,
        fixture_generator_sha256=hashlib.sha256(
            inspect.getsource(synthetic).encode()
        ).hexdigest(),
        rss_start_bytes=rss_start,
        sampled_peak_rss_bytes=max(samples),
        incremental_peak_rss_bytes=max(samples) - rss_start,
        memory_sample_interval_ms=10,
        sample_grain_persistence_override=os.environ.get(
            "GHSCI_PERSIST_SAMPLE_GRAIN", "0"
        ),
        logical_result_counts=logical_counts,
        tasks={
            slug: task.performance_json.model_dump(mode="json")
            for slug, task in tasks.items()
            if task.performance_json is not None
        },
    )
