"""Tier 2 — the project-database handoff in ``launch_run``'s worker path.

Launching a subprocess ingest is a cross-process mutex handoff: the API drops
its cached project handle so the worker can open the file read-write
exclusively. The handoff has a gap — between the release and the worker's own
open the database belongs to nobody — and a project-DB read landing there
re-opens it read-write in the API and caches it, so the worker's open fails and
the whole ingest dies on a DuckDB lock error.

``project_db_locked`` answers that read from ``WorkerSupervisor.is_tracked``, so
the invariant these tests pin is an ordering one: the run must read as tracked
*before* the handle is released, and stay tracked from then on.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.launch.run_launcher import LaunchContext, launch_run
from ghsci.orchestration.worker_runner import WorkerSupervisor
from ghsci.storage.ids import ProjectId, RunId

pytestmark = pytest.mark.unit


class _FakeHandle:
    def __init__(self, run_id: RunId) -> None:
        self.run_id = run_id
        self.terminal_status: str | None = None


class _FakeJob:
    def __init__(self, run_id: RunId) -> None:
        self.run_id = run_id


class _RecordingBackend:
    """Records whether the run read as tracked at the moment the handle was
    released — the instant the race turns on."""

    def __init__(self, supervisor: WorkerSupervisor, run_id: RunId) -> None:
        self._supervisor = supervisor
        self._run_id = run_id
        self.tracked_at_release: bool | None = None

    def close_project_backend(self, project_id: ProjectId) -> bool:
        self.tracked_at_release = self._supervisor.is_tracked(self._run_id)
        return True


# Where the worker's events would land; the fake spawns never send any.
_PROGRESS: Any = object()


def _launch(supervisor: WorkerSupervisor, backend: Any, job: Any) -> Any:
    return launch_run(
        context=LaunchContext(worker_supervisor=supervisor),
        backend=backend,
        run_row=None,
        use_worker=True,
        project_id=ProjectId(uuid4()),
        build_job=lambda: job,
        build_orch=lambda: (None, None),
        progress_backend=_PROGRESS,
    )


def test_the_run_reads_as_locked_before_the_handle_is_released() -> None:
    rid = RunId(uuid4())
    supervisor = WorkerSupervisor(spawn=lambda job, **kwargs: _FakeHandle(job.run_id))
    backend = _RecordingBackend(supervisor, rid)

    _launch(supervisor, backend, _FakeJob(rid))

    assert backend.tracked_at_release is True, (
        "the project database was readable while it belonged to nobody"
    )
    assert supervisor.is_tracked(rid) is True, "the spawned worker takes over"


def test_a_job_that_cannot_be_built_does_not_cost_the_handle() -> None:
    """Nothing was handed over, so nothing should have been given up."""
    rid = RunId(uuid4())
    supervisor = WorkerSupervisor(spawn=lambda job, **kwargs: _FakeHandle(job.run_id))
    backend = _RecordingBackend(supervisor, rid)

    def _broken_job() -> Any:
        raise RuntimeError("cannot serialize the job")

    with pytest.raises(RuntimeError, match="cannot serialize"):
        launch_run(
            context=LaunchContext(worker_supervisor=supervisor),
            backend=backend,
            run_row=None,
            use_worker=True,
            project_id=ProjectId(uuid4()),
            build_job=_broken_job,
            build_orch=lambda: (None, None),
            progress_backend=_PROGRESS,
        )

    assert backend.tracked_at_release is None, "the handle was never released"
    assert supervisor.is_tracked(rid) is False, "and nothing stayed reserved"


# --- The cross-process claim ------------------------------------------
#
# `is_tracked` closes the gap only for readers that consult it, and three did
# not. The handoff claim is a real file lock, so it refuses a reader that never
# heard of the supervisor — including one in a process that has just restarted
# and has no supervisor state at all.


def _deployment(tmp_path: Path) -> Any:
    from ghsci.settings import DeploymentConfig

    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )


def _launch_with_deployment(
    supervisor: WorkerSupervisor,
    backend: Any,
    job: Any,
    tmp_path: Path,
    project_id: ProjectId,
    **kwargs: Any,
) -> Any:
    return launch_run(
        context=LaunchContext(
            worker_supervisor=supervisor, deployment=_deployment(tmp_path)
        ),
        backend=backend,
        run_row=None,
        use_worker=True,
        project_id=project_id,
        build_job=lambda: job,
        build_orch=lambda: (None, None),
        progress_backend=_PROGRESS,
        **kwargs,
    )


def test_the_claim_is_held_before_release_and_survives_the_spawn(
    tmp_path: Path,
) -> None:
    """Continuous ownership, and the descriptor reaching the child.

    The claim must already be held when the API lets go, and must still be held
    after the launcher returns — by the worker, via the inherited fd.
    """
    from ghsci.storage.duckdb.backend import _resolve_project_path
    from ghsci.storage.project_lease import probe

    rid = RunId(uuid4())
    project_id = ProjectId(uuid4())
    db = _resolve_project_path(_deployment(tmp_path), project_id)
    claimed_at_release: dict[str, bool] = {}
    inherited: dict[str, tuple[int, ...]] = {}

    class _Backend(_RecordingBackend):
        def close_project_backend(self, _project_id: ProjectId) -> bool:
            claimed_at_release["yes"] = probe(db) is not None
            return True

    def spawn(job: Any, **kwargs: Any) -> Any:
        fds = kwargs.get("inherit_fds", ())
        inherited["fds"] = fds
        # Stand in for the child process: `dup` produces a second descriptor on
        # the SAME open file description, exactly as `pass_fds` does across a
        # fork. Without this the fake spawn holds nothing, and `detach` would
        # look identical to `release` — which is the one distinction that matters.
        inherited["dups"] = tuple(os.dup(fd) for fd in fds)
        return _FakeHandle(job.run_id)

    supervisor = WorkerSupervisor(spawn=spawn)
    try:
        _launch_with_deployment(
            supervisor, _Backend(supervisor, rid), _FakeJob(rid), tmp_path, project_id
        )

        assert claimed_at_release.get("yes") is True, (
            "the database was unclaimed at the moment the API let go of it"
        )
        assert inherited["fds"], "the claim's descriptor must reach the worker"
        assert probe(db) is not None, (
            "the launcher released the claim instead of detaching it, so the "
            "project is available to any reader while the worker runs"
        )
    finally:
        for fd in inherited.get("dups", ()):
            os.close(fd)

    # And when the "worker" goes away, the kernel frees it — no cleanup code.
    assert probe(db) is None


def test_a_failed_spawn_releases_the_claim(tmp_path: Path) -> None:
    """Nobody inherited it, so leaving it held would wedge the project.

    The kernel only frees an flock when its holder exits — for the API that is a
    restart, which is far too long to lose a project for.
    """
    from ghsci.storage.duckdb.backend import _resolve_project_path
    from ghsci.storage.project_lease import probe

    rid = RunId(uuid4())
    project_id = ProjectId(uuid4())
    db = _resolve_project_path(_deployment(tmp_path), project_id)

    def broken_spawn(job: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no worker for you")

    supervisor = WorkerSupervisor(spawn=broken_spawn)
    with pytest.raises(RuntimeError, match="no worker"):
        _launch_with_deployment(
            supervisor,
            _RecordingBackend(supervisor, rid),
            _FakeJob(rid),
            tmp_path,
            project_id,
        )

    assert probe(db) is None, "a failed launch must not leave the project claimed"
