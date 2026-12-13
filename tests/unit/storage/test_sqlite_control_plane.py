"""Tier 2 — the SQLite control plane's own machinery.

The repository *behaviour* is pinned by the contract tier against both backends.
What is tested here is the layer underneath it, which has no DuckDB counterpart
to compare against: bootstrap, the migration ledger, the transaction scope, and
the frozen value encoding (ADR 0003 §5.1, §5.3).

Most of these guard a failure mode that is silent rather than loud — a wrong
migration path that yields an empty database, a timestamp encoding whose lexical
order stops matching chronological order, a rollback that reports success.
"""

from __future__ import annotations

import shutil
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from ghsci.storage._migrations import Migration, MigrationChecksumMismatch, checksum
from ghsci.storage.sqlite._serde import (
    from_json_text,
    from_timestamp_text,
    scenario_key,
    to_json_text,
    to_timestamp_text,
    to_uuid_text,
)
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.connection import (
    close_connection,
    open_connection,
    open_in_memory,
)
from ghsci.storage.sqlite.migrations import (
    CONTROL_MIGRATIONS,
    MigrationRunner,
    split_statements,
)
from ghsci.storage.sqlite.transaction import atomic, execute

# Tier 2 runs as ``-m unit``; without the marker this module is collected by a
# bare pytest run but silently absent from ``make test-fast``, which is the gate
# that actually blocks a commit. Applied module-wide, matching
# tests/unit/storage/test_migration_runner.py.
pytestmark = pytest.mark.unit

# --- Bootstrap -------------------------------------------------------


def test_bootstrap_is_repeatable(tmp_path: Path) -> None:
    """Opening the same database twice applies migrations exactly once.

    P1's deployment gate: a clean bootstrap has to be re-runnable, because the
    cutover procedure runs it against a directory that may already be half
    initialized.
    """
    first = SqliteControlPlane(tmp_path / "global.sqlite")
    tables_first = _tables(first)
    first.close()

    second = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        assert _tables(second) == tables_first
        assert second.integrity_check() == []
    finally:
        second.close()


def test_bootstrap_declares_every_table(tmp_path: Path) -> None:
    """The full inventory, asserted exactly.

    An equality assertion rather than a subset: a table that appears without
    anyone noticing is how two databases claiming the same ledger version end up
    with different schemas.
    """
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        tables = _tables(plane)
        assert tables == {
            "_migration",
            # 0001 — control plane
            "incidents",
            "project_config_snapshot",
            "project_layers_manifest",
            "projects",
            # 0002 — workflow
            "workflow_runs",
            "phase_runs",
            "task_runs",
            "task_dependencies",
            "task_attempts",
            "phase_outputs",
            "project_phase_state",
            "workflow_phase_invalidations",
            "user_storage_usage",
            # 0003 — filesystem cache metadata + coordination
            "cache_sources",
            "cache_project_sources",
            "cache_artifacts",
            "cache_artifact_generations",
            "cache_artifact_members",
            "cache_leases",
            # 0004 — one-to-one task telemetry extension
            "task_run_performance",
            # 0005 — multi-user project isolation (21_MULTI_USER.md §7.2)
            "legacy_upload_mapping",
            "ownership_transfer_operation",
            "ownership_transfer_asset",
            # 0006 — resumable project deletion (21_MULTI_USER.md §7.2)
            "project_deletion_operation",
            "project_deletion_stage",
            # 0009 — live byte count of a task's download
            "task_run_downloads",
            # 0010 — a project's sealed secrets (a timetable link's key)
            "project_secret",
            # 0012 — a project's study area drawn small, for its card
            "region_thumbnail",
            # 0014 — one-time imports into the plane (spec D7)
            "control_plane_import",
        }
        # runs/tasks are superseded by phase_runs/task_runs (ADR D4), never
        # recreated for compatibility.
        assert "runs" not in tables
        assert "tasks" not in tables
    finally:
        plane.close()


def test_integrity_check_is_clean_on_a_fresh_database(tmp_path: Path) -> None:
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        assert plane.integrity_check() == []
    finally:
        plane.close()


def test_workflow_schema_uses_only_canonical_source_update_policy(
    tmp_path: Path,
) -> None:
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        columns = {
            row[1] for row in plane._con.execute("PRAGMA table_info(workflow_runs)")
        }
        assert "source_update_mode" in columns
        assert "source_preflight_completed" in columns
        assert "recompute_policy" in columns
        assert "force" not in columns
        assert "force_refresh" not in columns
    finally:
        plane.close()


def test_upgrading_drops_the_workflow_event_log_and_keeps_the_workflows(
    tmp_path: Path,
) -> None:
    """0008 on a database that already holds events.

    The log and its sequence allocator go; the workflow they described stays,
    with no dangling reference left behind.
    """
    before = tmp_path / "before_0008"
    before.mkdir()
    for sql in sorted(CONTROL_MIGRATIONS.glob("*.sql")):
        if sql.name < "0008":
            shutil.copy(sql, before / sql.name)
    now = to_timestamp_text(datetime(2026, 8, 1, 12, 0, tzinfo=UTC))
    project, workflow = str(uuid4()), str(uuid4())
    con = open_connection(tmp_path / "global.sqlite")
    MigrationRunner(con).apply_directory(before)
    with atomic(con):
        con.execute(
            "INSERT INTO projects (id, codename, name, created_at) "
            "VALUES (?, 'lp', 'LP', ?)",
            (project, now),
        )
        con.execute(
            "INSERT INTO workflow_runs (id, project_id, scenario_key, scope, "
            "target_phase, status, workflow_definition_json, "
            "workflow_definition_hash, created_by, code_version, created_at) "
            "VALUES (?, ?, '', 'required', 'indicator_computation', 'succeeded', "
            "'{}', 'h', 'tester', 'v1', ?)",
            (workflow, project, now),
        )
        con.execute(
            "INSERT INTO workflow_events (workflow_run_id, sequence, event_type, "
            "payload_json, created_at) VALUES (?, 1, 'workflow_started', '{}', ?)",
            (workflow, now),
        )
    close_connection(con)

    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        assert "workflow_events" not in _tables(plane)
        columns = {
            row[1] for row in plane._con.execute("PRAGMA table_info(workflow_runs)")
        }
        assert "next_event_sequence" not in columns
        stored = plane.workflow.get_workflow(workflow)
        assert stored is not None
        assert stored.status == "succeeded"
        assert plane.integrity_check() == []
    finally:
        plane.close()


def test_upgrading_keeps_source_pins_and_learns_their_bytes_later(
    tmp_path: Path,
) -> None:
    """0011 on a database that already holds a project's OSM pin.

    The pin stays, with no bytes recorded until the project's next successful
    run, and the retained-payload view answers from the start.
    """
    before = tmp_path / "before_0011"
    before.mkdir()
    for sql in sorted(CONTROL_MIGRATIONS.glob("*.sql")):
        if sql.name < "0011":
            shutil.copy(sql, before / sql.name)
    now = to_timestamp_text(datetime(2026, 10, 1, 12, 0, tzinfo=UTC))
    project = str(uuid4())
    con = open_connection(tmp_path / "global.sqlite")
    MigrationRunner(con).apply_directory(before)
    with atomic(con):
        con.execute(
            "INSERT INTO projects (id, codename, name, created_at) "
            "VALUES (?, 'lp', 'LP', ?)",
            (project, now),
        )
        con.execute(
            "INSERT INTO cache_sources (id, provider, source_key, source_uri, "
            "selector_fingerprint, upstream_validator, created_at, updated_at) "
            "VALUES (?, 'osm_extract', 'selector', 'https://x/a.osm.pbf', "
            "'selector', ?, ?, ?)",
            (str(uuid4()), "0" * 32, now, now),
        )
        con.execute(
            "INSERT INTO cache_project_sources (project_id, loader_role, provider, "
            "source_key, identity_sha256, selected_at) "
            "VALUES (?, 'osm', 'osm_extract', 'selector', 'identity', ?)",
            (project, now),
        )
    close_connection(con)

    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        pin = plane.cache_catalog.get_project_source(project, "osm")
        assert pin is not None
        assert (pin.identity_sha256, pin.content_sha256) == ("identity", None)
        assert plane.cache_catalog.list_retained_artifacts() == []
        assert plane.integrity_check() == []
    finally:
        plane.close()


def test_close_leaves_no_wal_sidecar(tmp_path: Path) -> None:
    """The cutover archives the database file; a live -wal would be left behind."""
    path = tmp_path / "global.sqlite"
    plane = SqliteControlPlane(path)
    with atomic(plane._con):  # noqa: SLF001 - asserting on the file, not the API
        plane._con.execute(  # noqa: SLF001
            "INSERT INTO projects (id, codename, name, created_at) VALUES (?,?,?,?)",
            (str(uuid4()), "c", "n", to_timestamp_text(datetime.now(UTC))),
        )
    plane.close()

    wal = path.with_name(path.name + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0


# --- Migration ledger ------------------------------------------------


def test_checksum_drift_on_an_applied_migration_raises() -> None:
    """An edited migration is drift, not a new migration.

    Recovery is a new file with a higher number; silently re-applying an edited
    body would leave two databases with the same ledger and different schemas.
    """
    con = open_in_memory()
    runner = MigrationRunner(con)
    body = "CREATE TABLE t (a TEXT) STRICT;"
    runner.apply_migrations(
        [
            Migration(
                id="0001_x.sql",
                path=Path("0001_x.sql"),
                sql=body,
                checksum=checksum(body),
            )
        ]
    )

    edited = body + "\nCREATE TABLE u (b TEXT) STRICT;"
    with pytest.raises(MigrationChecksumMismatch):
        runner.apply_migrations(
            [
                Migration(
                    id="0001_x.sql",
                    path=Path("0001_x.sql"),
                    sql=edited,
                    checksum=checksum(edited),
                )
            ]
        )


def test_a_failing_migration_records_nothing() -> None:
    """Body and ledger row commit together, or neither does.

    ``executescript`` would break this: it issues an implicit COMMIT before
    running, so the body would land outside the transaction that writes the
    ledger row and a half-applied file would report itself as never applied.
    """
    con = open_in_memory()
    runner = MigrationRunner(con)
    body = "CREATE TABLE ok (a TEXT) STRICT;\nCREATE TABLE ok (a TEXT) STRICT;"

    with pytest.raises(sqlite3.OperationalError):
        runner.apply_migrations(
            [
                Migration(
                    id="0001_bad.sql",
                    path=Path("0001_bad.sql"),
                    sql=body,
                    checksum=checksum(body),
                )
            ]
        )

    assert runner.applied() == {}
    assert (
        con.execute("SELECT count(*) FROM sqlite_master WHERE name = 'ok'").fetchone()[
            0
        ]
        == 0
    )


def test_pristine_bootstrap_rolls_back_every_migration_on_late_failure() -> None:
    con = open_in_memory()
    runner = MigrationRunner(con)
    first = "CREATE TABLE first_table (a TEXT) STRICT;"
    broken = "CREATE TABLE broken (a TEXT) STRICT; INVALID SQL;"

    with pytest.raises(sqlite3.Error):
        runner.apply_migrations(
            [
                Migration(
                    "0001_first.sql", Path("0001_first.sql"), first, checksum(first)
                ),
                Migration(
                    "0002_broken.sql", Path("0002_broken.sql"), broken, checksum(broken)
                ),
            ]
        )

    assert runner.applied() == {}
    assert (
        con.execute(
            "SELECT count(*) FROM sqlite_master WHERE name = 'first_table'"
        ).fetchone()[0]
        == 0
    )


def test_split_statements_respects_string_literals() -> None:
    """A semicolon inside a literal must not split one statement into two."""
    statements = split_statements(
        "CREATE TABLE t (a TEXT) STRICT;\nINSERT INTO t VALUES ('x;y');\n"
    )
    assert len(statements) == 2
    assert "'x;y'" in statements[1]


# --- Transactions ----------------------------------------------------


def test_atomic_rolls_back_on_error() -> None:
    con = _table()
    with pytest.raises(RuntimeError):
        with atomic(con):
            con.execute("INSERT INTO t VALUES ('a')")
            raise RuntimeError("boom")
    assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 0


def test_atomic_is_reentrant_and_the_outermost_block_commits() -> None:
    """Adapters compose without any of them knowing if it is the outer caller."""
    con = _table()
    with atomic(con):
        con.execute("INSERT INTO t VALUES ('a')")
        with atomic(con):
            con.execute("INSERT INTO t VALUES ('b')")
    assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 2


def test_inner_failure_rolls_back_the_whole_outer_block() -> None:
    con = _table()
    with pytest.raises(RuntimeError):
        with atomic(con):
            con.execute("INSERT INTO t VALUES ('a')")
            with atomic(con):
                raise RuntimeError("boom")
    assert con.execute("SELECT count(*) FROM t").fetchone()[0] == 0


def test_execute_returns_the_affected_row_count() -> None:
    """The row count is the ownership decision in ADR 0003 D7.

    Callers branch on whether a conditional UPDATE matched rather than
    re-reading the row they tried to claim, so a wrong count is a lost or
    duplicated claim.
    """
    con = _table()
    with atomic(con):
        con.execute("INSERT INTO t VALUES ('a')")
    assert execute(con, "UPDATE t SET a = 'b' WHERE a = 'a'") == 1
    assert execute(con, "UPDATE t SET a = 'c' WHERE a = 'nope'") == 0


# --- Frozen encoding -------------------------------------------------


def test_timestamps_sort_lexically_in_chronological_order() -> None:
    """Fixed width is the point.

    These columns are compared with ``<`` and ordered by ``ORDER BY`` as TEXT.
    ``isoformat()`` omits ``.000000`` when microseconds are zero, which happens
    to sort correctly only by the accident that ``+`` sorts below ``.``.
    """
    base = datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)
    moments = [
        base,
        base + timedelta(microseconds=1),
        base + timedelta(seconds=1),
        base + timedelta(days=1),
    ]
    encoded = [to_timestamp_text(m) for m in moments]

    assert encoded == sorted(encoded)
    assert len({len(e) for e in encoded}) == 1, "encoding must be fixed width"


def test_timestamps_normalise_to_utc_before_encoding() -> None:
    """A non-UTC aware datetime must not store its local wall clock.

    This is exactly the DuckDB bug the incident contract found: storing local
    wall clock and reading it back naive shifts every value by the host offset.
    """
    plus_two = timezone(timedelta(hours=2))
    same_moment = datetime(2026, 8, 1, 14, 0, 0, tzinfo=plus_two)

    assert to_timestamp_text(same_moment) == to_timestamp_text(
        datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)
    )
    assert from_timestamp_text(to_timestamp_text(same_moment)) == same_moment


def test_naive_timestamps_are_assumed_utc() -> None:
    assert to_timestamp_text(datetime(2026, 8, 1, 12, 0, 0)) == to_timestamp_text(
        datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)
    )


def test_uuids_are_canonicalised_not_passed_through() -> None:
    """An upper-case id must not become a row a lookup can never find."""
    raw = uuid4()
    assert to_uuid_text(str(raw).upper()) == str(raw)
    assert to_uuid_text(raw) == str(raw)
    assert to_uuid_text(None) is None
    assert UUID(to_uuid_text(raw) or "")


def test_json_is_canonical_so_columns_compare_as_text() -> None:
    assert to_json_text({"b": 1, "a": 2}) == to_json_text({"a": 2, "b": 1})
    assert from_json_text(to_json_text({"a": [1, {"b": None}]})) == {
        "a": [1, {"b": None}]
    }


def test_scenario_key_gives_baseline_a_non_null_discriminator() -> None:
    """ADR 0003 D15.

    SQLite treats NULLs as distinct in unique indexes, so a nullable
    ``scenario_id`` cannot carry uniqueness and every baseline row would look
    unique — the one-active-workflow guarantee would silently not hold.
    """
    assert scenario_key(None) == ""
    scenario = uuid4()
    assert scenario_key(scenario) == str(scenario)


# --- Helpers ---------------------------------------------------------


def _tables(plane: SqliteControlPlane) -> set[str]:
    rows = plane._con.execute(  # noqa: SLF001 - schema assertion, not a public API
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {r["name"] for r in rows}


def _table() -> Any:
    con = open_in_memory()
    con.execute("CREATE TABLE t (a TEXT) STRICT")
    return con


def test_saving_a_draft_stamps_the_owner_when_given(tmp_path: Path) -> None:
    """Every write stamps ``owner_id`` when the caller names one, updates
    included; omitting it keeps the stored owner."""

    plane = SqliteControlPlane(tmp_path / "control.sqlite")
    try:
        projects = plane.project_config
        pid = uuid4()
        projects.save_draft(
            pid, name="P", codename="p", config={}, create_if_absent=True
        )

        stamped = projects.save_draft(
            pid, name="P", codename="p", config={}, owner_id="alice"
        )
        kept = projects.save_draft(pid, name="P", codename="p", config={})

        assert stamped.owner_id == "alice"
        assert kept.owner_id == "alice"
        assert projects.get_project(pid).owner_id == "alice"
    finally:
        plane.close()
