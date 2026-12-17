"""Tier 3 — invariants the workflow schema enforces structurally.

ADR 0003 D7 puts correctness in the database rather than in Python convention:
ownership is decided by whether a conditional UPDATE matched, and uniqueness by
partial indexes. Those guarantees are only real if the constraints exist, so
each one is asserted here against the actual schema rather than trusted from a
reading of the migration.

These are deliberately SQL-level. The repositories that will wrap them do not
exist yet, and a constraint that only holds because the repository happens to
check first is not a structural invariant.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.sqlite._serde import scenario_key, to_timestamp_text
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.transaction import atomic

pytestmark = pytest.mark.contract

NOW = to_timestamp_text(datetime(2026, 8, 1, 12, 0, tzinfo=UTC))


@pytest.fixture
def con(tmp_path: Path) -> Iterator[Any]:
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        yield plane._con  # noqa: SLF001 - schema-level assertions by design
    finally:
        plane.close()


@pytest.fixture
def project(con: Any) -> str:
    pid = str(uuid4())
    con.execute(
        "INSERT INTO projects (id, codename, name, created_at) VALUES (?, ?, ?, ?)",
        (pid, "las-palmas", "Las Palmas", NOW),
    )
    return pid


def _workflow(
    con: Any,
    project_id: str,
    *,
    status: str = "running",
    scenario_id: str | None = None,
    idempotency_key: str | None = None,
) -> str:
    wid = str(uuid4())
    con.execute(
        "INSERT INTO workflow_runs (id, project_id, scenario_id, scenario_key, scope, "
        "target_phase, status, workflow_definition_json, workflow_definition_hash, "
        "idempotency_key, created_by, code_version, created_at) "
        "VALUES (?, ?, ?, ?, 'required', 'indicator_computation', ?, '{}', 'h', ?, "
        "'tester', 'v1', ?)",
        (
            wid,
            project_id,
            scenario_id,
            scenario_key(scenario_id),
            status,
            idempotency_key,
            NOW,
        ),
    )
    return wid


def _phase(
    con: Any,
    workflow_id: str,
    *,
    key: str = "data_preparation",
    position: int = 100,
    status: str = "running",
) -> str:
    pid = str(uuid4())
    con.execute(
        "INSERT INTO phase_runs (id, workflow_run_id, phase_key, phase_version, "
        "position, status, created_at) VALUES (?, ?, ?, 1, ?, ?, ?)",
        (pid, workflow_id, key, position, status, NOW),
    )
    return pid


def _task(con: Any, phase_run_id: str, *, key: str, status: str = "ready") -> str:
    tid = str(uuid4())
    con.execute(
        "INSERT INTO task_runs (id, phase_run_id, task_key, task_kind, node_ref, "
        "required, status, created_at) VALUES (?, ?, ?, 'loader_step', ?, 1, ?, ?)",
        (tid, phase_run_id, key, key, status, NOW),
    )
    return tid


def _output(
    con: Any, project_id: str, phase_run_id: str, *, generation: int = 1
) -> str:
    oid = str(uuid4())
    con.execute(
        "INSERT INTO phase_outputs (id, project_id, scenario_id, scenario_key, "
        "phase_key, phase_version, generation, phase_run_id, input_fingerprint, "
        "upstream_output_ids_json, created_at) "
        "VALUES (?, ?, NULL, '', 'data_preparation', 1, ?, ?, 'fp', '[]', ?)",
        (oid, project_id, generation, phase_run_id, NOW),
    )
    return oid


# --- One active workflow ---------------------------------------------


def test_baseline_workflows_collide_even_though_scenario_id_is_null(
    con: Any, project: str
) -> None:
    """The exact case a nullable unique index would silently allow (ADR D15).

    SQLite treats NULLs as distinct, so an index on ``scenario_id`` would let
    every baseline workflow look unique and the guarantee would not hold — for
    the only scenario value the product actually uses today.
    """
    first = _workflow(con, project, scenario_id=None)
    assert (
        con.execute(
            "SELECT scenario_key FROM workflow_runs WHERE id = ?", (first,)
        ).fetchone()[0]
        == ""
    )

    with pytest.raises(sqlite3.IntegrityError):
        _workflow(con, project, scenario_id=None)


def test_scenario_key_cannot_disagree_with_scenario_id(con: Any, project: str) -> None:
    """A denormalized key is only safe if the database keeps it honest."""
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "INSERT INTO workflow_runs (id, project_id, scenario_id, scenario_key, "
            "scope, target_phase, status, workflow_definition_json, "
            "workflow_definition_hash, created_by, code_version, created_at) "
            "VALUES (?, ?, NULL, 'not-empty', 'required', 'x', 'pending', '{}', 'h', "
            "'t', 'v', ?)",
            (str(uuid4()), project, NOW),
        )


# --- Durable idempotency ---------------------------------------------


def test_idempotency_key_is_unique_per_project(con: Any, project: str) -> None:
    first = _workflow(con, project, idempotency_key="k-1")
    con.execute("UPDATE workflow_runs SET status = 'succeeded' WHERE id = ?", (first,))
    with pytest.raises(sqlite3.IntegrityError):
        _workflow(con, project, idempotency_key="k-1")


def test_null_idempotency_keys_do_not_collide(con: Any, project: str) -> None:
    """The partial index must exempt NULL, or unkeyed requests would conflict."""
    first = _workflow(con, project, idempotency_key=None)
    con.execute("UPDATE workflow_runs SET status = 'succeeded' WHERE id = ?", (first,))
    _workflow(con, project, idempotency_key=None)  # must not raise


# --- Phase and task state --------------------------------------------


def test_phase_status_rejects_partial_success(con: Any, project: str) -> None:
    """ADR D6 removed it. Optional failures are warnings on a succeeded phase."""
    workflow = _workflow(con, project)
    with pytest.raises(sqlite3.IntegrityError):
        _phase(con, workflow, status="partial_success")


def test_a_phase_key_appears_once_per_workflow(con: Any, project: str) -> None:
    workflow = _workflow(con, project)
    _phase(con, workflow, key="data_preparation", position=100)
    with pytest.raises(sqlite3.IntegrityError):
        _phase(con, workflow, key="data_preparation", position=200)


def test_task_key_is_unique_within_a_phase(con: Any, project: str) -> None:
    phase = _phase(con, _workflow(con, project))
    _task(con, phase, key="region")
    with pytest.raises(sqlite3.IntegrityError):
        _task(con, phase, key="region")


def test_a_task_cannot_depend_on_itself(con: Any, project: str) -> None:
    """The cheapest cycle, and the one a planner bug produces most easily."""
    phase = _phase(con, _workflow(con, project))
    task = _task(con, phase, key="region")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO task_dependencies VALUES (?, ?)", (task, task))


# --- The claim protocol (ADR D14) ------------------------------------


def test_attempt_numbers_do_not_repeat(con: Any, project: str) -> None:
    phase = _phase(con, _workflow(con, project))
    task = _task(con, phase, key="region")
    insert = (
        "INSERT INTO task_attempts (id, task_run_id, attempt_number, "
        "execution_token, process_boot_id, status) VALUES (?, ?, 1, ?, 'boot', "
        "'starting')"
    )
    con.execute(insert, (str(uuid4()), task, "t1"))
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(insert, (str(uuid4()), task, "t2"))


# --- Publication and freshness ---------------------------------------


def test_a_phase_run_publishes_at_most_one_output(con: Any, project: str) -> None:
    """Publication is idempotent: a reconciler that retries after a crash
    between the project marker and this commit must not mint a second output."""
    phase = _phase(con, _workflow(con, project))
    _output(con, project, phase, generation=1)
    with pytest.raises(sqlite3.IntegrityError):
        _output(con, project, phase, generation=2)


def test_generation_is_unique_per_project_scenario_and_phase(
    con: Any, project: str
) -> None:
    workflow = _workflow(con, project)
    first = _phase(con, workflow, key="data_preparation", position=100)
    second = _phase(con, workflow, key="indicator_computation", position=200)
    _output(con, project, first, generation=1)
    with pytest.raises(sqlite3.IntegrityError):
        _output(con, project, second, generation=1)


def test_staleness_needs_both_a_time_and_a_cause(con: Any, project: str) -> None:
    """ "Stale" with no invalidating output is unexplainable in the UI, which has
    to name what changed."""
    phase = _phase(con, _workflow(con, project))
    output = _output(con, project, phase)
    con.execute(
        "INSERT INTO project_phase_state VALUES (?, '', 'data_preparation', ?, 1, "
        "'fp', NULL, NULL, NULL, ?)",
        (project, output, NOW),
    )
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "UPDATE project_phase_state SET stale_since = ? WHERE project_id = ?",
            (NOW, project),
        )


def test_a_current_output_cannot_be_deleted(con: Any, project: str) -> None:
    """RESTRICT, not CASCADE: history stays readable and a pointer never dangles."""
    phase = _phase(con, _workflow(con, project))
    output = _output(con, project, phase)
    con.execute(
        "INSERT INTO project_phase_state VALUES (?, '', 'data_preparation', ?, 1, "
        "'fp', NULL, NULL, NULL, ?)",
        (project, output, NOW),
    )
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("DELETE FROM phase_outputs WHERE id = ?", (output,))


# --- Deletion --------------------------------------------------------


def test_deleting_a_project_cascades_the_whole_workflow_tree(
    con: Any, project: str
) -> None:
    """P2's gate. Everything execution-shaped is CASCADE from the project."""
    workflow = _workflow(con, project)
    phase = _phase(con, workflow)
    task = _task(con, phase, key="region")
    con.execute(
        "INSERT INTO task_attempts (id, task_run_id, attempt_number, "
        "execution_token, process_boot_id, status) VALUES (?, ?, 1, 't', 'b', "
        "'starting')",
        (str(uuid4()), task),
    )

    with atomic(con):
        con.execute("DELETE FROM projects WHERE id = ?", (project,))

    for table in (
        "workflow_runs",
        "phase_runs",
        "task_runs",
        "task_attempts",
    ):
        assert con.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0, table
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
