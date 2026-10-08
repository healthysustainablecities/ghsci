"""Tier 3 — apply worker as a real subprocess (spawn + fd-3 pipe + reader).

Drives ``spawn_worker`` with a FAKE worker process (``tests._support
.fake_apply_worker``) so the spawn/pipe/reader-thread/crash-handling wiring is
exercised end-to-end with an actual child process — fast + deterministic, no
real loader chain. (The real worker running the real apply is covered by the
live verification.)
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.orchestration.worker_ipc import WorkerJob
from ghsci.orchestration.worker_runner import spawn_worker
from ghsci.settings import DeploymentConfig, RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_population_source, make_project_config
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.integration

_FAKE_WORKER = [sys.executable, "-m", "tests._support.fake_apply_worker"]


def _job(run_id: Any, pid: ProjectId, tmp_path: Path) -> WorkerJob:
    dep = DeploymentConfig.model_validate({"storage": {"data_dir": str(tmp_path)}})
    return WorkerJob(
        run_id=run_id,
        project_id=pid,
        config_snapshot_id=run_id,  # unused by the fake worker
        config_json="{}",
        deployment_json=dep.model_dump_json(),
        scratch_dir=str(tmp_path / "scratch"),
        code_version="test",
    )


def _open_run(backend: Any, pid: ProjectId) -> Any:
    cfg = make_project_config(
        name="sub",
        codename="sub",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="test"
    )
    return backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="data_preparation",
        intent_json={},
        scenario_id=None,
        created_by="api",
        code_version="test",
    )


@pytest.mark.integration
def test_spawn_worker_success_applies_events_in_separate_process(
    tmp_path: Path,
) -> None:
    with duckdb_backend(tmp_path / "api") as backend:
        pid = ProjectId(uuid4())
        run = _open_run(backend, pid)

        handle = spawn_worker(
            _job(run.id, pid, tmp_path), backend=backend, bus=None, _argv=_FAKE_WORKER
        )
        assert handle.wait(timeout=30), "worker did not reach terminal in time"
        assert handle.terminal_status == "succeeded"
        # Ran in a DIFFERENT process.
        assert handle.pid != 0
        # The reader materialized the worker's events into the real global backend.
        assert backend.run.get(run.id).status == "succeeded"
        tasks = backend.task.list_for_run(run.id)
        assert len(tasks) == 1 and tasks[0].status == "succeeded"


@pytest.mark.integration
def test_spawn_worker_crash_marks_run_failed(tmp_path: Path, monkeypatch: Any) -> None:
    with duckdb_backend(tmp_path / "api") as backend:
        pid = ProjectId(uuid4())
        run = _open_run(backend, pid)

        monkeypatch.setenv("GHSCI_FAKE_WORKER_MODE", "crash")
        handle = spawn_worker(
            _job(run.id, pid, tmp_path), backend=backend, bus=None, _argv=_FAKE_WORKER
        )
        assert handle.wait(timeout=30)
        # A worker that died without a terminal event must leave the run failed,
        # not stranded running — so the API never blocks subsequent applies.
        assert handle.terminal_status == "failed"
        assert backend.run.get(run.id).status == "failed"


@pytest.mark.integration
def test_a_worker_that_fails_before_dispatch_leaves_a_run_incident(
    tmp_path: Path,
) -> None:
    """The REAL worker, given a configuration it cannot even read.

    Nothing has a task yet when preparation fails (the resolver refusing the
    configuration fails the same way), so only a run-scoped incident can tell
    the failure screen why; the crash guard used to report the run failed
    without one.
    """
    with duckdb_backend(tmp_path / "api") as backend:
        pid = ProjectId(uuid4())
        run = _open_run(backend, pid)

        handle = spawn_worker(_job(run.id, pid, tmp_path), backend=backend, bus=None)
        assert handle.wait(timeout=60), "worker did not reach terminal in time"
        assert backend.run.get(run.id).status == "failed"
        incident = backend.incident.root_for_run(str(run.id))
        assert incident is not None, "the worker's crash guard recorded no incident"
        assert incident.task_id is None
        assert incident.component == "worker"
        assert incident.technical_summary
