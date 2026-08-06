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
from ghsci.storage.errors import DbConnectionClosedError, DbLockedError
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


def _read(project_backend: object) -> object:
    """Any statement that reaches DuckDB. The query is irrelevant; being a real
    native round-trip through the serialized wrapper is the whole point."""
    return project_backend.source_catalog.list()  # type: ignore[attr-defined]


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


def test_a_failed_open_leaves_no_lease_behind(
    backend: DuckdbBackend,
    deployment: DeploymentConfig,
    project_id: ProjectId,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A project whose open fails must still be openable afterwards.

    ``open_project_connection`` hands back a connection *and* the lease guarding
    it; everything after that point owns the pair. It used to own it without a
    ``try``, so a migration failure leaked both — and because the handle was
    never cached, nothing would ever release them. Every later open then saw the
    lease held and refused: one project bricked until the process restarted, and
    a prime suspect for a delete that answers "a run is in progress" forever.
    """
    from ghsci.storage.duckdb import backend as backend_module

    boom = RuntimeError("migration exploded")

    def failing_apply(self: object, directory: Path) -> None:
        raise boom

    monkeypatch.setattr(
        backend_module.MigrationRunner, "apply_directory", failing_apply
    )
    with pytest.raises(RuntimeError, match="migration exploded"):
        backend.open_project_backend(project_id)
    monkeypatch.undo()

    # The proof: the lease is free. Acquiring it here would raise ProjectDbBusy
    # if the failed open had kept it (flock conflicts per open file description,
    # so being the same process is no reprieve).
    lease = ProjectDbLease(
        _resolve_project_path(deployment, project_id), role="maintenance"
    )
    lease.acquire()
    lease.release()
    # And the project opens normally on the retry.
    assert backend.open_project_backend(project_id) is not None


def test_close_releases_the_file_before_it_releases_the_lease(
    backend: DuckdbBackend, deployment: DeploymentConfig, project_id: ProjectId
) -> None:
    """After ``close_project_backend`` another process opens on the FIRST try.

    ``DuckdbProjectBackend.close`` releases the ownership lease on the contract
    that DuckDB has already let the file go. Closing only the root connection
    left every per-thread cursor object alive, which risks making that contract
    a lie — lease free, file still held — and the handover then costs the worker
    a ``DbLockedError`` and a retry storm instead of an open.
    """
    import subprocess
    import sys

    project_backend = backend.open_project_backend(project_id)
    # Touch it from a second thread so there are two cursors to close, not one.
    import threading

    thread = threading.Thread(target=lambda: _read(project_backend))
    thread.start()
    thread.join()

    assert backend.close_project_backend(project_id)

    path = _resolve_project_path(deployment, project_id)
    opened = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-c",
            f"import duckdb; duckdb.connect({str(path)!r}).close(); print('OPENED')",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert "OPENED" in opened.stdout, opened.stderr


def test_readers_racing_a_close_get_a_typed_error_not_a_crash(
    backend: DuckdbBackend, project_id: ProjectId
) -> None:
    """Closing under live readers must be survivable, and typed.

    The cache pops the handle under its lock and closes it outside — so a reader
    that took the handle a moment earlier is still using it while it closes, and
    a reader arriving a moment later re-opens while the outgoing connection is
    still letting the file go. Both are fine *provided* close serialises against
    in-flight statements; before it did, the first case was concurrent native
    access to one DuckDB instance, which is the heap corruption ``threadsafe``
    exists to prevent.

    Two survivable outcomes, and the test asserts the set is exactly these two:
    ``DbConnectionClosedError`` (our statement was running when it closed) and
    ``ProjectDbBusy`` (we tried to re-open while the outgoing handle still owned
    the file). Both are typed, both are retryable 409s. Anything else — an
    untyped error, or no error because the process died — is the failure.
    """
    import threading

    backend.open_project_backend(project_id)
    errors: list[BaseException] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            try:
                _read(backend.open_project_backend(project_id))
            except BaseException as exc:  # noqa: BLE001 - the point of the test
                errors.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for thread in threads:
        thread.start()
    try:
        for _ in range(25):
            backend.close_project_backend(project_id)
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=30)

    unexpected = [
        e for e in errors if not isinstance(e, DbConnectionClosedError | ProjectDbBusy)
    ]
    assert not unexpected, f"unexpected error types from racing readers: {unexpected}"
