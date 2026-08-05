"""Tier 4 — the ownership gate is structural, not remembered.

The bug this closes: three code paths opened a project database read-write
without consulting ``project_db_locked``, so a poll arriving while a phase
launched could take the file from the worker that was about to open it, and the
whole ingest died with ``worker crashed: DbLockedError``. The old guard worked
only for callers who remembered to ask.

So the assertion that matters here is not "the API returns 409" — it is that
``duckdb.connect`` is **never reached**. A gate that lives below every caller
cannot be forgotten by a route added next year.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.duckdb import connection as connection_module
from ghsci.storage.duckdb.backend import _resolve_project_path
from ghsci.storage.errors import DbLockedError
from ghsci.storage.ids import ProjectId
from ghsci.storage.project_lease import (
    ProjectDbBusy,
    ProjectDbHandoff,
    ProjectDbLease,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def deployment(tmp_path: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )


@pytest.fixture
def backend(deployment: DeploymentConfig) -> Iterator[DuckdbBackend]:
    instance = DuckdbBackend(deployment)
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def project_id() -> ProjectId:
    return ProjectId(uuid4())


def test_a_claimed_project_is_refused_before_duckdb_is_touched(
    backend: DuckdbBackend,
    deployment: DeploymentConfig,
    project_id: ProjectId,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole point of the redesign, in one assertion.

    A read landing in the launch window must not merely *fail* — it must not
    reach the file at all. Reaching it is what stole the database from the worker.
    """
    connects: list[str] = []
    real_connect = connection_module.duckdb.connect

    def recording_connect(*args: object, **kwargs: object) -> object:
        connects.append(str(args[0]) if args else "")
        return real_connect(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(connection_module.duckdb, "connect", recording_connect)

    handoff = ProjectDbHandoff(_resolve_project_path(deployment, project_id))
    handoff.acquire()
    try:
        with pytest.raises(ProjectDbBusy):
            backend.open_project_backend(project_id)
        assert connects == [], "the gate must sit BELOW duckdb.connect, not beside it"
    finally:
        handoff.release()

    # And once the claim clears, the same call works — the gate refuses, it does
    # not break.
    backend.open_project_backend(project_id)
    assert connects, "the open must proceed normally once nobody holds the project"


def test_closing_the_handle_releases_the_lease_for_the_next_process(
    backend: DuckdbBackend, deployment: DeploymentConfig, project_id: ProjectId
) -> None:
    """The handover, from the API's side.

    Ordering is the contract: the lease must not become available until DuckDB
    has actually let the file go, or the worker takes the lease and then fails
    its own open — which is the original bug wearing a different hat.
    """
    path = _resolve_project_path(deployment, project_id)
    backend.open_project_backend(project_id)

    with pytest.raises(ProjectDbBusy):
        ProjectDbLease(path, role="worker").acquire()

    assert backend.close_project_backend(project_id) is True

    # Both the lease AND the file, together.
    worker_lease = ProjectDbLease(path, role="worker")
    worker_lease.acquire()
    try:
        import duckdb

        duckdb.connect(str(path)).close()
    finally:
        worker_lease.release()


def test_a_foreign_duckdb_holder_surfaces_as_a_typed_lock_error(
    backend: DuckdbBackend, deployment: DeploymentConfig, project_id: ProjectId
) -> None:
    """A pre-existing orphan holds the file but none of our locks.

    It predates this mechanism (or crashed before taking a lease), so the gate
    lets it through and DuckDB refuses instead. That must still be the typed,
    retryable 409 rather than a raw IOException.
    """
    path = _resolve_project_path(deployment, project_id)
    backend.open_project_backend(project_id)
    backend.close_project_backend(project_id)

    import subprocess
    import sys

    holder = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-c",
            # Bound to a name on purpose: an unassigned connection is refcounted
            # straight back to closed and would hold nothing.
            f"import duckdb,time; con = duckdb.connect({str(path)!r}); "
            'print("READY", flush=True); time.sleep(30)',
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    assert "READY" in holder.stdout.readline()
    try:
        with pytest.raises(DbLockedError) as caught:
            backend.open_project_backend(project_id)
        # Naming the holder is what turns "locked, good luck" into a diagnosis.
        assert caught.value.context.get("holder_pid") == holder.pid
    finally:
        holder.kill()
        holder.wait(timeout=10)
