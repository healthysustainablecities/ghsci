"""Tier 1 — apply-worker IPC protocol + worker-side adapters.

Covers the wire schema (`worker_ipc`) and the fakes (`worker_adapters`) the
worker subprocess uses to run the unchanged Orchestrator without a global DB.
No subprocess, no DB.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.orchestration import worker_ipc
from ghsci.orchestration.worker import _resolve_worker_apply_args
from ghsci.orchestration.worker_adapters import (
    WorkerEventBus,
    WorkerGlobalBackend,
    stream_emitter,
)
from ghsci.orchestration.worker_ipc import (
    Heartbeat,
    LogEvent,
    RunComplete,
    RunRunning,
    TaskComplete,
    TaskReady,
    TaskRunning,
    TasksPlanned,
    WorkerJob,
)
from ghsci.performance import TaskPerformanceMetrics
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.ids import (
    ConfigSnapshotId,
    IndicatorResultSetId,
    IngestionRunId,
    ProjectId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.run import RunRow
from ghsci.storage.interfaces.task import TaskRow, TaskWrite

pytestmark = pytest.mark.unit


def _now() -> datetime:
    return datetime(2026, 6, 6, 12, 0, 0, tzinfo=UTC)


def _run_row(run_id: RunId) -> RunRow:
    return RunRow(
        id=run_id,
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        kind="data_preparation",
        status="pending",
        created_by="api",
        code_version="test",
        created_at=_now(),
    )


def _task_writes(run_id: RunId, n: int = 2) -> list[TaskWrite]:
    return [
        TaskWrite(
            id=TaskId(uuid4()),
            run_id=run_id,
            kind="loader_step",
            node_ref=f"prov.role{i}.keys",
            status="pending",
        )
        for i in range(n)
    ]


# --- wire schema round-trip --------------------------------------------------


@pytest.mark.unit
def test_each_event_round_trips() -> None:
    run_id = RunId(uuid4())
    tid = TaskId(uuid4())
    events: list[worker_ipc.WorkerEvent] = [
        TasksPlanned(tasks=_task_writes(run_id)),
        RunRunning(run_id=run_id, started_at=_now()),
        TaskReady(task_id=tid),
        TaskRunning(task_id=tid, started_at=_now()),
        TaskComplete(
            task_id=tid,
            status="succeeded",
            completed_at=_now(),
            ingestion_run_id=IngestionRunId(uuid4()),
            performance_json=TaskPerformanceMetrics(
                wall_seconds=1.5,
                phases={"derive_and_filter": 1.0},
                db_statement_count=2,
            ),
        ),
        RunComplete(run_id=run_id, status="succeeded", completed_at=_now()),
        LogEvent(message="hello", pid=4242),
        Heartbeat(ts=_now()),
    ]
    for ev in events:
        parsed = worker_ipc.parse_line(ev.model_dump_json())
        assert parsed == ev
        assert parsed.type == ev.type


@pytest.mark.unit
def test_parse_rejects_unknown_type_and_extra_fields() -> None:
    with pytest.raises(Exception):  # noqa: B017 - pydantic ValidationError
        worker_ipc.parse_line('{"type": "nope"}')
    with pytest.raises(Exception):  # noqa: B017
        worker_ipc.parse_line(
            '{"type": "heartbeat", "ts": "2026-06-06T12:00:00Z", "extra": 1}'
        )


@pytest.mark.unit
def test_emit_and_read_events_stream_round_trip() -> None:
    buf = io.StringIO()
    out = [
        RunRunning(run_id=RunId(uuid4()), started_at=_now()),
        Heartbeat(ts=_now()),
    ]
    for ev in out:
        worker_ipc.emit(buf, ev)
    buf.seek(0)
    got = list(worker_ipc.read_events(buf))
    assert got == out


# --- worker-side adapters ----------------------------------------------------


def test_completed_outputs_cross_the_job_boundary_and_survive_replanning() -> None:
    run_id = RunId(uuid4())
    [write] = _task_writes(run_id, n=1)
    write = write.model_copy(
        update={"kind": "indicator_compute", "node_ref": "grid_area_sqkm"}
    )
    completed = TaskRow(
        id=write.id,
        run_id=run_id,
        kind=write.kind,
        node_ref=write.node_ref,
        status="succeeded",
        indicator_result_set_id=IndicatorResultSetId(uuid4()),
        attempt=2,
        created_at=_now(),
        completed_at=_now(),
    )
    run = _run_row(run_id)
    job = WorkerJob(
        run_id=run_id,
        project_id=run.project_id,
        config_snapshot_id=run.config_snapshot_id,
        config_json="{}",
        deployment_json="{}",
        scratch_dir="scratch",
        code_version="test",
        completed_task_keys=[write.node_ref],
        completed_tasks=[completed],
    )
    received = WorkerJob.model_validate_json(job.model_dump_json())
    captured: list[worker_ipc.WorkerEvent] = []
    worker = WorkerGlobalBackend(
        run_row=run, emit=captured.append, completed_tasks=received.completed_tasks
    )
    assert worker.task.bulk_insert_tasks([write]) == [completed]
    assert worker.task.get(write.id) == completed
    assert worker.task.list_for_run(run_id) == [completed]
    assert len(captured) == 1 and isinstance(captured[0], TasksPlanned)
    with pytest.raises(ValueError, match="resumed plan"):
        worker.task.bulk_insert_tasks([write.model_copy(update={"node_ref": "other"})])


@pytest.mark.parametrize("wrong", ["run", "status"])
def test_worker_rejects_incompatible_completed_task_rows(wrong: str) -> None:
    run = _run_row(RunId(uuid4()))
    completed = TaskRow(
        id=TaskId(uuid4()),
        run_id=RunId(uuid4()) if wrong == "run" else run.id,
        kind="indicator_compute",
        node_ref="grid_area_sqkm",
        status="succeeded" if wrong == "run" else "running",
        created_at=_now(),
    )
    with pytest.raises(ValueError, match="succeeded tasks of this run"):
        WorkerGlobalBackend(
            run_row=run, emit=lambda event: None, completed_tasks=[completed]
        )


@pytest.mark.unit
def test_global_backend_emits_and_returns_rows() -> None:
    captured: list[worker_ipc.WorkerEvent] = []
    run_id = RunId(uuid4())
    g = WorkerGlobalBackend(run_row=_run_row(run_id), emit=captured.append)

    writes = _task_writes(run_id, n=2)
    rows = g.task.bulk_insert_tasks(writes)
    assert [r.id for r in rows] == [w.id for w in writes]
    assert isinstance(captured[-1], TasksPlanned)

    running = g.run.mark_run_running(run_id, started_at=_now())
    assert running.status == "running" and running.started_at == _now()
    assert isinstance(captured[-1], RunRunning)

    tid = writes[0].id
    g.task.transition_ready([tid])
    assert g.task.get(tid).status == "ready"
    assert isinstance(captured[-1], TaskReady)

    mr = g.task.mark_task_running(tid, started_at=_now())
    assert mr.status == "running"
    assert isinstance(captured[-1], TaskRunning)
    assert mr.id == tid

    irid = IngestionRunId(uuid4())
    done = g.task.complete_task(
        tid,
        status="succeeded",
        completed_at=_now(),
        ingestion_run_id=irid,
        performance_json=TaskPerformanceMetrics(wall_seconds=2.5),
    )
    assert done.status == "succeeded"
    assert done.ingestion_run_id == irid
    tc = captured[-1]
    assert isinstance(tc, TaskComplete)
    assert tc.status == "succeeded" and tc.ingestion_run_id == irid
    assert tc.performance_json is not None
    assert tc.performance_json.wall_seconds == 2.5

    final = g.run.complete_run(run_id, status="succeeded", completed_at=_now())
    assert final.status == "succeeded" and final.id == run_id
    assert isinstance(captured[-1], RunComplete)


@pytest.mark.unit
def test_stream_emitter_writes_jsonl() -> None:
    buf = io.StringIO()
    run_id = RunId(uuid4())
    g = WorkerGlobalBackend(run_row=_run_row(run_id), emit=stream_emitter(buf))
    g.run.mark_run_running(run_id, started_at=_now())
    buf.seek(0)
    [ev] = list(worker_ipc.read_events(buf))
    assert isinstance(ev, RunRunning) and ev.run_id == run_id


@pytest.mark.unit
def test_event_bus_cancellation_flag() -> None:
    bus = WorkerEventBus()
    run_id = RunId(uuid4())
    assert bus.is_cancelled(run_id) is False
    bus.request_cancel(run_id)
    assert bus.is_cancelled(run_id) is True
    bus.clear_cancellation(run_id)  # no-op for the worker; flag stays set
    assert bus.is_cancelled(run_id) is True


# --- apply-args wiring -------------------------------------------------------


def _job(tmp_path: Path) -> WorkerJob:
    # config_json/deployment_json are parsed in main() before the helper runs, so
    # the helper never reads them — dummy values are fine for the wiring test.
    # An apply job always carries the mandatory canonical pop + osm params (the
    # API's Phase-1 staging produced them); the worker reassembles the whole
    # StaticApplyConfigResult from them.
    return WorkerJob(
        run_id=RunId(uuid4()),
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        config_json="{}",
        deployment_json="{}",
        scratch_dir=str(tmp_path / "scratch"),
        code_version="test",
        staging_dir=str(tmp_path / "staging"),
        canonical_pop_params={"source_path": "pop.tif"},
        canonical_osm_params={"osm_extract_source": "Geofabrik"},
    )


@pytest.mark.unit
def test_worker_threads_population_cache_dir_into_resolve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The worker injects ``population_cache_dir`` (derived from its deployment's
    ``cache.dir``) so Mode-B population fetch gets ``fetch_cache_dir`` — the bug
    was the worker calling resolve_apply_args without it, unlike the in-process
    path. Also confirms the job's own fields (e.g. staging_dir) still thread through.
    """
    captured: dict[str, Any] = {}

    def _fake_resolve(config: Any, project_backend: Any, **kwargs: Any) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(
        "ghsci.orchestration.resolver.resolve_apply_args", _fake_resolve
    )

    deployment = DeploymentConfig(storage={"data_dir": str(tmp_path / "d")})
    job = _job(tmp_path)

    _resolve_worker_apply_args(deployment, object(), object(), job)

    assert captured["population_cache_dir"] == deployment.cache.dir_for("population")
    assert captured["population_cache_dir"] == tmp_path / "d" / "cache" / "population"
    # the same for the climate's monthly means: without it the resolver cannot say
    # where they are kept, and each hot-season layer reads them on every run
    assert captured["climate_cache_dir"] == deployment.cache.dir_for("climate")
    # The job's pre-staged canonical params are handed over as the WHOLE
    # StaticApplyConfigResult (the single-result signature that removed the
    # per-source re-staging fallback) — not as separate kwargs.
    static_config = captured["static_config"]
    assert static_config.canonical_pop_params == {"source_path": "pop.tif"}
    assert static_config.canonical_osm_params == {"osm_extract_source": "Geofabrik"}


@pytest.mark.unit
def test_worker_threads_the_staged_custom_areas_file_into_resolve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The worker reassembles the static config field by field, so a field left out
    here reaches the loader as no file, and only the worker path shows it."""
    params = {
        "source_path": str(tmp_path / "staging" / "areas.gpkg"),
        "name_column": None,
    }
    job = _job(tmp_path).model_copy(update={"canonical_custom_areas_params": params})
    job = WorkerJob.model_validate_json(job.model_dump_json())

    captured: dict[str, Any] = {}

    def _fake_resolve(config: Any, project_backend: Any, **kwargs: Any) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(
        "ghsci.orchestration.resolver.resolve_apply_args", _fake_resolve
    )

    deployment = DeploymentConfig(storage={"data_dir": str(tmp_path / "d")})
    _resolve_worker_apply_args(deployment, object(), object(), job)

    assert captured["static_config"].canonical_custom_areas_params == params


@pytest.mark.unit
def test_worker_threads_canonical_gtfs_params_into_resolve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The API's Phase-1 staging already produced canonical (preset-merged +
    sandbox-staged) GTFS source params; the worker must hand them to
    ``resolve_apply_args`` — exactly like ``canonical_osm_params`` — so the
    resolver's fallback doesn't re-derive AND RE-STAGE a second copy of every
    GTFS zip per apply. Asserts the value survives the WorkerJob JSON
    round-trip (the real stdin handoff) and reaches the resolver kwarg.
    """
    gtfs_params = [
        {"source_path": str(tmp_path / "staging" / "feed_a.zip"), "agency": "a"},
        {"source_path": str(tmp_path / "staging" / "feed_b.zip")},
    ]
    job = _job(tmp_path).model_copy(update={"canonical_gtfs_params": gtfs_params})
    # Round-trip through the wire format, as worker_runner → worker.main() does.
    job = WorkerJob.model_validate_json(job.model_dump_json())
    assert job.canonical_gtfs_params == gtfs_params

    captured: dict[str, Any] = {}

    def _fake_resolve(config: Any, project_backend: Any, **kwargs: Any) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(
        "ghsci.orchestration.resolver.resolve_apply_args", _fake_resolve
    )

    deployment = DeploymentConfig(storage={"data_dir": str(tmp_path / "d")})
    _resolve_worker_apply_args(deployment, object(), object(), job)

    # The canonical GTFS params reach the resolver INSIDE the reassembled
    # static_config (not a separate kwarg), so the resolver never re-stages.
    static_config = captured["static_config"]
    assert static_config.canonical_gtfs_params == gtfs_params
    assert static_config.canonical_osm_params == {"osm_extract_source": "Geofabrik"}
    assert static_config.canonical_pop_params == {"source_path": "pop.tif"}
    assert static_config.canonical_region_params is None


# --- run_kind (ingest vs indicator_computation) -------------------------------------


@pytest.mark.unit
def test_worker_job_run_kind_defaults_to_apply_and_round_trips(
    tmp_path: Path,
) -> None:
    """``run_kind`` defaults to ``apply`` (every existing producer keeps its
    semantics) and survives the JSON stdin handoff for ``indicator_computation``."""
    job = _job(tmp_path)
    assert job.run_kind == "data_preparation"

    ind = job.model_copy(update={"run_kind": "indicator_computation"})
    round_tripped = WorkerJob.model_validate_json(ind.model_dump_json())
    assert round_tripped.run_kind == "indicator_computation"


@pytest.mark.unit
def test_resolve_run_phases_apply_is_ingest_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An ``apply`` job resolves the loader chain and NO indicator slugs —
    apply runs are ingest-only after the run split."""
    from ghsci.orchestration.worker import _resolve_run_phases

    class _FakeApplyArgs:
        loader_classes = [object]
        sources = {"region": "src-1"}
        params_by_role = {"region": {}}
        network_mode = "walking"

    monkeypatch.setattr(
        "ghsci.orchestration.resolver.resolve_apply_args",
        lambda config, project_backend, **kwargs: _FakeApplyArgs(),
    )

    deployment = DeploymentConfig(storage={"data_dir": str(tmp_path / "d")})
    phases = _resolve_run_phases(deployment, object(), object(), _job(tmp_path))

    assert phases["indicator_slugs"] == []
    assert phases["loader_classes"] == [object]
    assert phases["sources"] == {"region": "src-1"}
    assert phases["network_mode"] == "walking"


@pytest.mark.unit
def test_resolve_run_phases_indicator_computation_has_no_loaders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An ``indicator_computation`` job resolves the schedulable slugs against prior
    project state and runs NO loaders; ``resolve_apply_args`` (which would
    re-stage sources / mutate the source catalog) must not be touched."""
    from ghsci.orchestration.resolver import IndicatorRunArgs
    from ghsci.orchestration.worker import _resolve_run_phases

    monkeypatch.setattr(
        "ghsci.orchestration.resolver.resolve_indicator_run_args",
        lambda config, project_backend: IndicatorRunArgs(
            indicator_slugs=["population_per_sqkm"], network_mode="cycling"
        ),
    )

    def _boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(
            "resolve_apply_args must not run for indicator_computation"
        )

    monkeypatch.setattr("ghsci.orchestration.resolver.resolve_apply_args", _boom)

    deployment = DeploymentConfig(storage={"data_dir": str(tmp_path / "d")})
    job = _job(tmp_path).model_copy(update={"run_kind": "indicator_computation"})
    phases = _resolve_run_phases(deployment, object(), object(), job)

    assert phases["loader_classes"] == []
    assert phases["sources"] == {}
    assert phases["params_by_role"] == {}
    assert phases["indicator_slugs"] == ["population_per_sqkm"]
    assert phases["network_mode"] == "cycling"


@pytest.mark.unit
def test_a_job_carries_phase_identity_when_a_workflow_owns_it(
    tmp_path: Path,
) -> None:
    """The worker cannot read the control plane, so phase identity travels in
    the job — the same reason the config and deployment do."""
    from ghsci.orchestration.worker_ipc import WorkerJob

    base = _job(tmp_path)
    owned = base.model_copy(
        update={"workflow_run_id": "wf-1", "phase_run_id": "phase-1"}
    )

    restored = WorkerJob.model_validate_json(owned.model_dump_json())
    assert restored.workflow_run_id == "wf-1"
    assert restored.phase_run_id == "phase-1"


@pytest.mark.unit
def test_a_job_without_a_workflow_is_still_valid(tmp_path: Path) -> None:
    """Both models coexist until the repoint.

    A run launched by the legacy routes has no phase, and a worker that
    demanded one could not be started by them.
    """
    from ghsci.orchestration.worker_ipc import WorkerJob

    restored = WorkerJob.model_validate_json(_job(tmp_path).model_dump_json())
    assert restored.workflow_run_id is None
    assert restored.phase_run_id is None


@pytest.mark.unit
def test_worker_threads_the_link_keys_and_the_link_deadline_into_resolve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A link's key reaches the worker in the job, over stdin like the revealed
    deployment, and the resolver with it; the link deadline is the deployment's."""
    job = _job(tmp_path).model_copy(
        update={"gtfs_link_queries": {"link-1": "api_key=s3cr3t"}}
    )
    job = WorkerJob.model_validate_json(job.model_dump_json())
    captured: dict[str, Any] = {}

    def _fake_resolve(config: Any, project_backend: Any, **kwargs: Any) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(
        "ghsci.orchestration.resolver.resolve_apply_args", _fake_resolve
    )
    deployment = DeploymentConfig(
        storage={"data_dir": str(tmp_path / "d")},
        gtfs={"link_download_deadline_s": 42.0},
    )
    _resolve_worker_apply_args(deployment, object(), object(), job)
    assert captured["gtfs_link_queries"] == {"link-1": "api_key=s3cr3t"}
    assert captured["gtfs_link_deadline_s"] == 42.0
    assert _job(tmp_path).gtfs_link_queries == {}
