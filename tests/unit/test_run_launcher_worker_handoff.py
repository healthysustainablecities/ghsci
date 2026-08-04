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

from typing import Any
from uuid import uuid4

import pytest

from ghsci.api.run_launcher import LaunchContext, launch_run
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


def _launch(supervisor: WorkerSupervisor, backend: Any, job: Any) -> Any:
    return launch_run(
        context=LaunchContext(worker_supervisor=supervisor),
        backend=backend,
        run_row=None,
        use_worker=True,
        project_id=ProjectId(uuid4()),
        build_job=lambda: job,
        build_orch=lambda: (None, None),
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
        )

    assert backend.tracked_at_release is None, "the handle was never released"
    assert supervisor.is_tracked(rid) is False, "and nothing stayed reserved"
