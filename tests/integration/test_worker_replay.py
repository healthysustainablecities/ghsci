"""Tier 2 — apply-worker event replay mirrors in-process dispatch.

Runs the **real** Orchestrator with the worker-side fakes (WorkerGlobalBackend +
WorkerEventBus) over a DuckDB project + the stub loader chain, captures the
emitted ``worker_ipc`` events, and replays them through the API-side reader
(``worker_runner.apply_event``) into a separate global backend. Asserts the replay
backend ends in exactly the run/task state the orchestrator produced — proving the
adapters + reader are a faithful mirror, WITHOUT spawning a subprocess.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.orchestration import Orchestrator, worker_runner
from ghsci.orchestration.worker_adapters import WorkerEventBus, WorkerGlobalBackend
from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.run import RunRow
from ghsci.testing import make_population_source, make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.stub_chain import (
    isolate_loaders,
    seed_backend_for_stub_chain,
    stub_apply_args,
)

pytestmark = pytest.mark.integration


class _CapturingBus:
    """Records publish/clear calls the reader makes (stands in for the SSE bus)."""

    def __init__(self) -> None:
        self.published: list[Any] = []
        self.cleared: list[Any] = []

    def publish(self, event: Any) -> None:
        self.published.append(event)

    def clear_cancellation(self, run_id: Any) -> None:
        self.cleared.append(run_id)


def _config() -> Any:
    return make_project_config(
        name="replay",
        codename="replay",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )


@pytest.mark.integration
def test_worker_events_replay_mirrors_in_process_dispatch(tmp_path: Path) -> None:
    pid = ProjectId(uuid4())
    cfg = _config()

    # Two coexisting global backends -> SEPARATE temp-file roots (DuckDB is
    # single-writer-per-file). ``api`` persists the run + receives the worker's
    # events; ``worker`` hosts the real Orchestrator + project backend.
    with (
        duckdb_backend(tmp_path / "api") as replay,
        duckdb_backend(tmp_path / "worker") as worker_backend,
    ):
        # API-side backend: persists the run (as open_apply_atomic would), then
        # receives the worker's events.
        replay.project_config.save_intent(pid, cfg)
        snap = replay.project_config.create_snapshot(
            pid, cfg, source="api", code_version="test"
        )
        run = replay.run.open_run(
            project_id=pid,
            config_snapshot_id=snap.id,
            kind="data_preparation",
            intent_json={},
            scenario_id=None,
            created_by="api",
            code_version="test",
        )
        run_id = run.id

        # Worker side: the real Orchestrator with the fakes + a real project backend.
        worker_project = worker_backend.open_project_backend(pid)
        seeded = seed_backend_for_stub_chain(worker_project)
        events: list[Any] = []
        worker_run_row = RunRow(
            id=run_id,
            project_id=pid,
            config_snapshot_id=snap.id,
            kind="data_preparation",
            status="pending",
            created_by="api",
            code_version="test",
            created_at=datetime.now(UTC),
        )
        worker_global = WorkerGlobalBackend(run_row=worker_run_row, emit=events.append)

        with isolate_loaders():
            args = stub_apply_args(seeded)
            orch = Orchestrator(
                global_backend=worker_global,
                project_backend=worker_project,
                project_id=pid,
                config_snapshot_id=snap.id,
                scratch_dir=tmp_path / "scratch",
                code_version="test",
                loader_classes=args["loader_classes"],
                indicator_slugs=[],  # apply is ingest-only
                sources=args["sources"],
                params_by_role=args["params_by_role"],
                network_mode=args["network_mode"],
                event_bus=WorkerEventBus(),
            )
            orch.prepare(run_row=worker_run_row)
            orch.dispatch()

        # The worker's own in-memory mirror reached success.
        assert worker_global._run.status == "succeeded"  # noqa: SLF001
        assert events, "worker emitted no events"

        # Replay the events into the API-side backend.
        bus = _CapturingBus()
        terminal = None
        for ev in events:
            result = worker_runner.apply_event(ev, backend=replay, bus=bus)
            if result is not None:
                terminal = result
        assert terminal == "succeeded"

        # Replay backend now mirrors exactly what the orchestrator did.
        assert replay.run.get(run_id).status == "succeeded"
        replay_tasks = {t.node_ref: t for t in replay.task.list_for_run(run_id)}
        worker_tasks = {
            t.node_ref: t
            for t in worker_global._tasks.values()  # noqa: SLF001
        }
        assert replay_tasks.keys() == worker_tasks.keys()
        for node_ref, wt in worker_tasks.items():
            rt = replay_tasks[node_ref]
            assert rt.status == wt.status == "succeeded"
            assert (rt.ingestion_run_id is not None) == (
                wt.ingestion_run_id is not None
            )
        # Loader tasks carry their cross-DB ingestion id (complete_task args survived).
        assert all(
            t.ingestion_run_id is not None
            for t in replay_tasks.values()
            if t.kind == "loader_step"
        )
        # SSE: a terminal run_status was published, plus the cancellation flag cleared.
        assert any(
            getattr(e, "event", None) == "run_status"
            and getattr(e, "status", None) == "succeeded"
            for e in bus.published
        )
        assert run_id in bus.cleared
        # The worker actually executed the real loaders (features landed in its db).
        assert (
            len(
                worker_project.feature.list_current_features(
                    feature_type_slug="grid_cell"
                )
            )
            > 0
        )
