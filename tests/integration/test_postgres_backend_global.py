"""The Postgres adapter's global repositories, against a real server.

These live here rather than in the contract tier for a reason worth stating: the
contract suite reaches every repository through a project, and `project_config`
is the slice the adapter has not built yet — so `tests/contract` currently skips
past `run`, `task`, `incident` and `project_layers_manifest` without exercising
them at all. This file drives them directly so the slice that exists is actually
covered, and it becomes redundant (and should be deleted) once the contract leg
runs green against Postgres.

Behaviour is asserted against what the DuckDB adapter does, because ADR 0007
invariant 1 says the editions differ in HOW, not in WHAT.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.storage.errors import NotFoundError, PreconditionFailedError  # noqa: E402
from ghsci.storage.ids import (  # noqa: E402
    ConfigSnapshotId,
    ProjectId,
    RunId,
    TaskId,
    new_row_id,
)
from ghsci.storage.interfaces.incident import IncidentWrite  # noqa: E402
from ghsci.storage.interfaces.task import TaskWrite  # noqa: E402
from ghsci.testing import make_project_config  # noqa: E402
from tests._support.backends import (  # noqa: E402
    POSTGRES_DSN_ENV,
)

_T0 = datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def backend(tmp_path: Any) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_be_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(dsn=dsn, schema=schema)
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def _project(backend: Any) -> tuple[ProjectId, ConfigSnapshotId]:
    """A project and its first snapshot, through the port.

    This used to insert both rows with raw SQL because `project_config` did not
    exist. It does now, so the helper goes through it — a test still writing its
    own SQL once there is a port for it pins a shape the adapter no longer has.

    The codename comes from the TAIL of the id, not the head. Row ids are UUIDv7,
    whose leading 48 bits are a millisecond timestamp, so two projects made in one
    test share that prefix and collide on ux_projects_owner_codename.
    """
    pid = ProjectId(new_row_id())
    config = make_project_config(codename=f"atlas-{str(pid)[-12:]}")
    backend.project_config.save_intent(pid, config)
    snapshot = backend.project_config.create_snapshot(
        pid, config, source="api", code_version="ghsci/0.1.0"
    )
    return pid, snapshot.id


def _open_run(backend: Any, pid: ProjectId, sid: ConfigSnapshotId, **kw: Any) -> Any:
    return backend.run.open_run(
        project_id=pid,
        config_snapshot_id=sid,
        kind=kw.pop("kind", "data_preparation"),
        intent_json=kw.pop("intent_json", {"reason": "test"}),
        scenario_id=None,
        created_by="tester",
        code_version="ghsci/0.1.0",
        **kw,
    )


def _wait_for_backend_exit(
    backend: Any, server_pid: int, timeout_s: float = 10.0
) -> None:
    """Until the server process ``server_pid`` has left ``pg_stat_activity``."""
    import time

    deadline = time.monotonic() + timeout_s
    while True:
        with backend._connections.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM pg_stat_activity WHERE pid = %s", (server_pid,)
            ).fetchone()
        if row is None:
            return
        assert time.monotonic() < deadline, f"backend {server_pid} never exited"
        time.sleep(0.05)


# ---- bootstrap ------------------------------------------------------


def test_opening_a_backend_twice_does_not_reapply_the_migrations(backend: Any) -> None:
    """The ledger, not `CREATE ... IF NOT EXISTS` everywhere. A second open of
    the same deployment — a second API worker starting — must find the schema
    already there and leave it alone."""
    with backend._connections.connection() as conn:
        applied = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM _migration ORDER BY name"
            ).fetchall()
        ]

    assert applied == [
        "0001_orchestration.sql",
        "0002_project.sql",
        "0003_feature_pagination.sql",
        "0004_drop_unused_ingestion_run_indexes.sql",
        "0005_run_launcher_lock.sql",
        "0006_rls_roles_policies.sql",
        "0007_snapshot_version_unique.sql",
        "0008_drop_dataset_preset.sql",
        "0009_indicator_result_generations.sql",
        "0010_provenance_side_tables.sql",
        "0011_partition_curated_by_project.sql",
        "0012_index_fillfactor.sql",
        "0013_partition_autovacuum.sql",
        "0014_indicator_result_without_feature_fk.sql",
        "0015_scoped_partition_statistics.sql",
        "0016_current_cell_key_unique.sql",
        "0017_pin_implicit_draft_aggregation.sql",
        "0018_pin_implicit_draft_defaults.sql",
        "0019_grid_pyramid.sql",
        "0020_scrub_gtfs_secret.sql",
        "0021_loader_artifact_proof.sql",
        "0022_partition_access.sql",
        "0023_scoped_partition_creation.sql",
        "0024_runtime_maintenance.sql",
        "0025_pin_legacy_defaults.sql",
    ]


def test_unqualified_names_resolve_across_every_schema(backend: Any) -> None:
    """One `search_path` covering the deployment's four schemas plus PostGIS's.
    The last entry is resolved from the server rather than assumed to be
    `public`: `geometry` lives wherever the extension was installed, and without
    it the project migration cannot even be applied."""
    with backend._connections.connection() as conn:
        for table in ("projects", "feature", "feature_v"):
            conn.execute(f"SELECT 1 FROM {table} LIMIT 0")  # noqa: S608


# ---- runs -----------------------------------------------------------


def test_a_run_round_trips_through_its_lifecycle(backend: Any) -> None:
    pid, sid = _project(backend)
    row = _open_run(backend, pid, sid)

    assert row.status == "pending"
    assert row.intent_json == {"reason": "test"}
    assert row.id.version == 7

    running = backend.run.mark_run_running(row.id, started_at=_T0)
    assert running.status == "running"
    assert running.started_at == _T0

    done = backend.run.complete_run(
        row.id, status="succeeded", completed_at=_T0 + timedelta(minutes=1)
    )
    assert done.status == "succeeded"
    assert backend.run.get(row.id).status == "succeeded"


def test_a_missing_run_raises_not_found(backend: Any) -> None:
    with pytest.raises(NotFoundError):
        backend.run.get(RunId(uuid4()))


def test_reconcile_orphaned_sweeps_the_dead_and_is_idempotent(backend: Any) -> None:
    """Since 0005 this sweeps on EVIDENCE, not on restart: a run whose
    launcher's advisory lock nobody holds. This process holds its own lock for
    as long as the backend is open, so making a run sweepable means marking its
    launcher dead — which is what the UPDATE below simulates. The launcher-
    liveness cases live in the dedicated tests further down."""
    pid, sid = _project(backend)
    orphan = _open_run(backend, pid, sid)
    settled = _open_run(backend, pid, sid)
    backend.run.complete_run(settled.id, status="succeeded", completed_at=_T0)
    with backend._connections.connection() as conn:
        conn.execute(
            "UPDATE runs SET launcher_lock_key = NULL WHERE id = %s", (orphan.id,)
        )

    assert backend.run.reconcile_orphaned() == 1
    assert backend.run.get(orphan.id).error == "orphaned"
    assert backend.run.get(settled.id).status == "succeeded"
    assert backend.run.reconcile_orphaned() == 0


# ---- tasks ----------------------------------------------------------


def test_tasks_insert_in_a_batch_and_read_back_in_order(backend: Any) -> None:
    """The baseline gives each row a distinct created_at one microsecond apart
    because `list_for_run` orders by it; equal timestamps make a batch's order
    arbitrary. Ported deliberately."""
    pid, sid = _project(backend)
    run = _open_run(backend, pid, sid)
    first, second = TaskId(uuid4()), TaskId(uuid4())
    written = backend.task.bulk_insert_tasks(
        [
            TaskWrite(id=first, run_id=run.id, kind="loader_step", node_ref="a"),
            TaskWrite(
                id=second,
                run_id=run.id,
                kind="indicator_compute",
                node_ref="b",
                depends_on_task_ids=[first],
            ),
        ]
    )

    assert [t.id for t in written] == [first, second]
    assert [t.id for t in backend.task.list_for_run(run.id)] == [first, second]
    assert backend.task.get(second).depends_on_task_ids == [first]


def test_a_task_batch_for_an_unknown_run_raises_not_found(backend: Any) -> None:
    """The baseline validates every run_id in a pre-flight loop because migration
    0002 drops the foreign key for a DuckDB limitation. Here the key is real, so
    the database refuses it — and the adapter translates that back into the same
    error type, so a caller cannot tell which one refused."""
    with pytest.raises(NotFoundError):
        backend.task.bulk_insert_tasks(
            [
                TaskWrite(
                    id=TaskId(uuid4()),
                    run_id=RunId(uuid4()),
                    kind="loader_step",
                    node_ref="a",
                )
            ]
        )


def test_claiming_a_task_twice_is_refused(backend: Any) -> None:
    """The guard is in the UPDATE's WHERE clause, not in a preceding SELECT. The
    baseline reads, checks, then writes, which is sound only while one writer is
    in the database — two workers claiming one task would both pass the check."""
    pid, sid = _project(backend)
    run = _open_run(backend, pid, sid)
    tid = TaskId(uuid4())
    backend.task.bulk_insert_tasks(
        [TaskWrite(id=tid, run_id=run.id, kind="loader_step", node_ref="a")]
    )

    assert backend.task.mark_task_running(tid, started_at=_T0).status == "running"
    with pytest.raises(PreconditionFailedError):
        backend.task.mark_task_running(tid, started_at=_T0)


def test_completing_a_task_keeps_ids_the_caller_did_not_pass(backend: Any) -> None:
    """COALESCE does the baseline's read-then-merge inside the statement."""
    pid, sid = _project(backend)
    run = _open_run(backend, pid, sid)
    tid = TaskId(uuid4())
    backend.task.bulk_insert_tasks(
        [TaskWrite(id=tid, run_id=run.id, kind="indicator_compute", node_ref="a")]
    )
    backend.task.mark_task_running(tid, started_at=_T0)
    result_set = uuid4()

    backend.task.complete_task(
        tid,
        status="succeeded",
        completed_at=_T0,
        indicator_result_set_id=result_set,
    )
    after = backend.task.complete_task(tid, status="succeeded", completed_at=_T0)

    assert after.indicator_result_set_id == result_set


def test_transition_ready_only_moves_pending_tasks(backend: Any) -> None:
    pid, sid = _project(backend)
    run = _open_run(backend, pid, sid)
    pending, claimed = TaskId(uuid4()), TaskId(uuid4())
    backend.task.bulk_insert_tasks(
        [
            TaskWrite(id=pending, run_id=run.id, kind="loader_step", node_ref="a"),
            TaskWrite(id=claimed, run_id=run.id, kind="loader_step", node_ref="b"),
        ]
    )
    backend.task.mark_task_running(claimed, started_at=_T0)

    backend.task.transition_ready([pending, claimed])

    assert backend.task.get(pending).status == "ready"
    assert backend.task.get(claimed).status == "running"


def test_deleting_a_project_s_tasks_leaves_another_project_alone(
    backend: Any,
) -> None:
    mine, my_snapshot = _project(backend)
    theirs, their_snapshot = _project(backend)
    my_run = _open_run(backend, mine, my_snapshot)
    their_run = _open_run(backend, theirs, their_snapshot)
    for run in (my_run, their_run):
        backend.task.bulk_insert_tasks(
            [
                TaskWrite(
                    id=TaskId(uuid4()), run_id=run.id, kind="loader_step", node_ref="a"
                )
            ]
        )

    backend.task.delete_for_project(mine)

    assert backend.task.list_for_run(my_run.id) == []
    assert len(backend.task.list_for_run(their_run.id)) == 1


# ---- incidents ------------------------------------------------------


def _incident(pid: ProjectId, run_id: RunId | None, **kw: Any) -> IncidentWrite:
    return IncidentWrite(
        id=str(uuid4()),
        project_id=str(pid),
        run_id=str(run_id) if run_id is not None else None,
        task_id=kw.pop("task_id", None),
        occurred_at=kw.pop("occurred_at", _T0),
        severity=kw.pop("severity", "error"),
        error_code="E_TEST",
        component="test",
        operation="op",
        user_message="something went wrong",
        technical_summary="detail",
        retryable=False,
        database_invalidated=False,
        code_version="ghsci/0.1.0",
        **kw,
    )


def test_recording_the_same_incident_twice_writes_one_row(backend: Any) -> None:
    """The id is minted by whoever caught the failure, including inside the apply
    worker, so a replayed IPC event must not write a second row."""
    pid, _ = _project(backend)
    write = _incident(pid, None)

    first = backend.incident.record(write)
    second = backend.incident.record(write)

    assert first.id == second.id
    assert len(backend.incident.list_for_project(str(pid))) == 1


def test_an_incident_timestamp_survives_the_round_trip(backend: Any) -> None:
    """The bug the baseline carries `_naive_utc` to avoid: DuckDB's naive
    TIMESTAMP converts an aware value to the writing host's LOCAL wall clock, so
    12:00Z came back as 14:00 on a UTC+2 host. TIMESTAMPTZ stores the instant, so
    there is nothing to normalise — asserted rather than assumed, because this is
    exactly the class of bug a port quietly reintroduces."""
    pid, _ = _project(backend)
    recorded = backend.incident.record(_incident(pid, None, occurred_at=_T0))

    assert recorded.occurred_at == _T0
    assert backend.incident.get(recorded.id).occurred_at == _T0


def test_keyset_paging_walks_incidents_without_repeating_one(backend: Any) -> None:
    """Keyset, not OFFSET. The cursor is a whole (occurred_at, created_at, id)
    tuple compared in one row-value comparison, which matches ORDER BY exactly."""
    pid, _ = _project(backend)
    for minute in range(5):
        backend.incident.record(
            _incident(pid, None, occurred_at=_T0 + timedelta(minutes=minute))
        )

    first = backend.incident.list_for_project(str(pid), limit=2)
    cursor = (first[-1].occurred_at, first[-1].created_at, first[-1].id)
    second = backend.incident.list_for_project(str(pid), limit=2, before=cursor)

    assert [i.occurred_at for i in first] == [
        _T0 + timedelta(minutes=4),
        _T0 + timedelta(minutes=3),
    ]
    assert {i.id for i in first}.isdisjoint({i.id for i in second})


def test_root_for_run_falls_back_through_its_three_tiers(backend: Any) -> None:
    """A failed run does not always contain a `fatal`: preparation failures,
    project-open errors and worker crashes produce runs whose incidents are only
    `error`. Without the fallbacks those runs have no root to point at."""
    pid, sid = _project(backend)
    run = _open_run(backend, pid, sid)
    assert backend.incident.root_for_run(str(run.id)) is None

    with_task = backend.incident.record(
        _incident(pid, run.id, task_id=str(uuid4()), occurred_at=_T0)
    )
    assert backend.incident.root_for_run(str(run.id)).id == with_task.id

    runwide = backend.incident.record(
        _incident(pid, run.id, occurred_at=_T0 + timedelta(minutes=1))
    )
    assert backend.incident.root_for_run(str(run.id)).id == runwide.id

    fatal = backend.incident.record(
        _incident(pid, run.id, severity="fatal", occurred_at=_T0 + timedelta(minutes=2))
    )
    assert backend.incident.root_for_run(str(run.id)).id == fatal.id


def test_deleting_incidents_reports_how_many_it_removed(backend: Any) -> None:
    """One statement where the baseline needs two — it SELECTs the ids only to
    count them."""
    pid, _ = _project(backend)
    other, _ = _project(backend)
    for _ in range(3):
        backend.incident.record(_incident(pid, None))
    backend.incident.record(_incident(other, None))

    assert backend.incident.delete_for_project(str(pid)) == 3
    assert backend.incident.list_for_project(str(pid)) == []
    assert len(backend.incident.list_for_project(str(other))) == 1


# ---- layers manifest ------------------------------------------------


def test_the_manifest_upserts_per_version_and_reads_the_newest(backend: Any) -> None:
    pid, _ = _project(backend)
    assert backend.project_layers_manifest.get(pid) is None

    backend.project_layers_manifest.put(
        project_id=pid, version="v1", manifest_json={"layers": ["a"]}
    )
    backend.project_layers_manifest.put(
        project_id=pid, version="v1", manifest_json={"layers": ["a", "b"]}
    )

    assert backend.project_layers_manifest.get(pid) == {"layers": ["a", "b"]}

    backend.project_layers_manifest.delete(pid)
    assert backend.project_layers_manifest.get(pid) is None


# ---- session guards ---------------------------------------------------


def _guarded_backend(tmp_path: Any, **kwargs: Any) -> Any:
    """A backend with explicit session settings, named like the `backend`
    fixture so parallel workers do not collide on one schema."""
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_guard_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    return PostgresBackend(dsn=dsn, schema=schema, **kwargs)


def test_every_pooled_connection_carries_the_session_guards(tmp_path: Any) -> None:
    """Set once per physical connection in `configure`, not per checkout.

    `application_name` is what makes a connection attributable in
    `pg_stat_activity` — without it every session in a shared cluster reads as
    an anonymous client. `idle_in_transaction_session_timeout` is the one that
    prevents an abandoned transaction from pinning the oldest xmin and quietly
    stopping autovacuum database-wide; a pool would otherwise keep that
    connection alive indefinitely.
    """
    handle = _guarded_backend(
        tmp_path,
        application_name="ghsci-test",
        idle_in_transaction_timeout_s=120,
        statement_timeout_s=7,
    )
    try:
        with handle._connections.connection() as conn:
            settings = dict(
                conn.execute(
                    "SELECT name, setting FROM pg_settings WHERE name IN "
                    "('application_name', 'idle_in_transaction_session_timeout', "
                    "'statement_timeout')"
                ).fetchall()
            )
        assert settings["application_name"] == "ghsci-test"
        assert settings["idle_in_transaction_session_timeout"] == "120000"
        assert settings["statement_timeout"] == "7000"
    finally:
        handle.drop_schemas()
        handle.close()


def test_statement_timeout_defaults_to_off(tmp_path: Any) -> None:
    """A curated apply legitimately runs for minutes on a metro-scale city, so
    the default must not be a limit that would kill one."""
    handle = _guarded_backend(tmp_path)
    try:
        with handle._connections.connection() as conn:
            (value,) = conn.execute("SHOW statement_timeout").fetchone()
        assert value == "0"
    finally:
        handle.drop_schemas()
        handle.close()


def test_an_apply_worker_takes_the_batch_statement_ceiling(
    tmp_path: Any, monkeypatch: Any
) -> None:
    """A worker's runaway statement must fail promptly. Under the API pool's
    no-limit default a London re-run spent 98 minutes in one query."""
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci.settings import DeploymentConfig
    from ghsci_server import open_postgres_backend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_role_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    deployment = DeploymentConfig.model_validate(
        {"storage": {"backend": "postgres", "dsn": dsn, "schema_name": schema}}
    )
    monkeypatch.setenv("GHSCI_PROCESS_ROLE", "worker")
    handle: Any = open_postgres_backend(deployment)
    try:
        with handle._connections.connection() as conn:
            (value,) = conn.execute("SHOW statement_timeout").fetchone()
        assert value == "30min"
    finally:
        handle.drop_schemas()
        handle.close()


# ---- launcher-scoped reconciliation -----------------------------------


def test_reconcile_spares_a_live_launcher_and_sweeps_the_dead(
    backend: Any, tmp_path: Any
) -> None:
    """The property the baseline cannot need and a shared server cannot skip.

    Three runs: one launched by THIS process (its advisory lock is held for as
    long as the backend is open), one stamped with a key nobody holds (its
    launcher died), one with no key at all (a pre-0005 row). Reconciliation
    must sweep the second and third and leave the first alone — "I restarted"
    is not evidence about someone else's work.
    """
    pid, sid = _project(backend)
    live = _open_run(backend, pid, sid)
    dead = _open_run(backend, pid, sid)
    legacy = _open_run(backend, pid, sid)
    with backend._connections.connection() as conn:
        # A key with no session holding it: a launcher that crashed.
        conn.execute(
            "UPDATE runs SET launcher_lock_key = 4242424242424242 WHERE id = %s",
            (dead.id,),
        )
        conn.execute(
            "UPDATE runs SET launcher_lock_key = NULL WHERE id = %s",
            (legacy.id,),
        )

    swept = backend.run.reconcile_orphaned()

    assert swept == 2
    assert backend.run.get(live.id).status == "pending"
    assert backend.run.get(dead.id).status == "failed"
    assert backend.run.get(dead.id).error == "orphaned"
    assert backend.run.get(legacy.id).status == "failed"


def test_reconcile_spares_another_replicas_live_runs(
    backend: Any, tmp_path: Any
) -> None:
    """The second replica is simulated by what it actually is to Postgres: a
    different session holding a different advisory lock. Its run must survive
    this process's reconciliation, and must sweep the moment that session is
    gone — the lock release IS the death notice, kill -9 included."""
    import psycopg

    dsn = os.environ.get(POSTGRES_DSN_ENV)
    pid, sid = _project(backend)
    other_key = 777000777000777
    other_run = _open_run(backend, pid, sid)

    other_session = psycopg.connect(dsn, autocommit=True)
    other_backend = other_session.info.backend_pid
    try:
        other_session.execute("SELECT pg_advisory_lock(%s)", (other_key,))
        with backend._connections.connection() as conn:
            conn.execute(
                "UPDATE runs SET launcher_lock_key = %s WHERE id = %s",
                (other_key, other_run.id),
            )

        assert backend.run.reconcile_orphaned() == 0
        assert backend.run.get(other_run.id).status == "pending"
    finally:
        other_session.close()

    # The locks go when the session's server process exits, which is after the
    # client has closed; on a loaded host the sweep could look in between.
    _wait_for_backend_exit(backend, other_backend)

    # The session is gone; the same sweep now has its evidence.
    assert backend.run.reconcile_orphaned() == 1
    assert backend.run.get(other_run.id).status == "failed"


def test_task_reconcile_follows_the_runs_scoping(backend: Any, tmp_path: Any) -> None:
    """Tasks carry no key of their own — they are reached through their run,
    so a live launcher's tasks survive and a dead one's sweep."""
    pid, sid = _project(backend)
    live_run = _open_run(backend, pid, sid)
    dead_run = _open_run(backend, pid, sid)
    live_id, dead_id = TaskId(new_row_id()), TaskId(new_row_id())
    backend.task.bulk_insert_tasks(
        [
            TaskWrite(id=live_id, run_id=live_run.id, kind="loader_step", node_ref="a"),
            TaskWrite(id=dead_id, run_id=dead_run.id, kind="loader_step", node_ref="a"),
        ]
    )
    with backend._connections.connection() as conn:
        conn.execute(
            "UPDATE runs SET launcher_lock_key = 5151515151 WHERE id = %s",
            (dead_run.id,),
        )

    assert backend.task.reconcile_orphaned() == 1
    assert backend.task.get(live_id).status == "pending"
    assert backend.task.get(dead_id).status == "failed"


def test_the_first_pooled_connection_decodes_enums_in_binary(backend: Any) -> None:
    """Enum OIDs are discovered on the setup connection BEFORE the pool opens,
    so the very first pooled connection has the text loaders registered. The
    prior ordering discovered them after bootstrap-through-the-pool and called
    pool.check(), which does not reconfigure healthy connections — a binary
    cursor then read enum columns as raw bytes."""
    with backend._connections.connection() as conn:
        with conn.cursor(binary=True) as cur:
            row = cur.execute("SELECT 'pending'::run_status").fetchone()
    assert row is not None
    assert row[0] == "pending"
    assert isinstance(row[0], str), f"binary enum decoded as {type(row[0])!r}"
