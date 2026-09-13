"""Tier 3 — deleting a project empties the control plane, cycle and all.

Two things are being pinned, and the second is why a naive version of this
test passes while production fails.

**The leak.** `SqliteProjectConfigRepository.delete_project` had zero
production callers, so the mirror `projects` row survived every project
deletion — and every `ON DELETE CASCADE` in `0002_workflow.sql` keys off that
row. Workflow, phase, task, incident and cache history for deleted projects
accumulated forever.

**The cycle.** The fan-out contains three `RESTRICT` edges, two of which point
at each other:

    phase_outputs.phase_run_id   -> phase_runs      ON DELETE RESTRICT
    phase_runs.reused_output_id  -> phase_outputs   ON DELETE RESTRICT

Neither side can be deleted first, and `PRAGMA defer_foreign_keys` does not
help — SQLite fires RESTRICT immediately even when deferred. So the deletion
must NULL the reuse pointer before touching either table.

A phase run only carries `reused_output_id` when a phase was skipped as
already-current, which is the ordinary case for an unchanged data-preparation
phase followed by a fresh indicator run. A fixture without one exercises none
of this and reports green.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.storage.interfaces.project_config import ProjectInUseError
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support.workflow_plane import seed_completed_workflow

pytestmark = pytest.mark.contract


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    instance = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        yield instance
    finally:
        instance.close()


def _project(plane: SqliteControlPlane, codename: str = "turin") -> str:
    project_id = str(uuid4())
    plane.project_config.save_draft(
        project_id, name="Turin", codename=codename, config={}, create_if_absent=True
    )
    return project_id


def _con(plane: SqliteControlPlane):  # type: ignore[no-untyped-def]
    return plane._con  # noqa: SLF001 - the test inspects the tables directly


_CHILD_TABLES = (
    "workflow_runs",
    "phase_outputs",
    "project_phase_state",
    "project_config_snapshot",
)


def _remaining(plane: SqliteControlPlane, project_id: str) -> dict[str, int]:
    con = _con(plane)
    counts = {
        table: con.execute(
            f"SELECT count(*) FROM {table} WHERE project_id = ?", (project_id,)
        ).fetchone()[0]
        for table in _CHILD_TABLES
    }
    counts["projects"] = con.execute(
        "SELECT count(*) FROM projects WHERE id = ?", (project_id,)
    ).fetchone()[0]
    # Reached only through their parents, so counted globally.
    for table in ("phase_runs", "task_runs"):
        counts[table] = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    return counts


def test_deleting_a_project_empties_the_control_plane(
    plane: SqliteControlPlane,
) -> None:
    project_id = _project(plane)
    seed_completed_workflow(plane, project_id)

    plane.project_config.delete_project(project_id)

    assert _remaining(plane, project_id) == dict.fromkeys(
        [*_CHILD_TABLES, "projects", "phase_runs", "task_runs"], 0
    )


def test_a_reused_output_does_not_block_deletion(plane: SqliteControlPlane) -> None:
    """The cycle. Without breaking the reuse pointer first this raises
    `FOREIGN KEY constraint failed`, and it is the ordinary shape for any
    project whose data-preparation phase was skipped as already-current."""

    project_id = _project(plane)
    ids = seed_completed_workflow(plane, project_id, reuse=True)
    assert (
        _con(plane)
        .execute(
            "SELECT reused_output_id FROM phase_runs WHERE id = ?", (ids["phase_b"],)
        )
        .fetchone()[0]
        == ids["output"]
    ), "fixture must actually exercise the cycle"

    plane.project_config.delete_project(project_id)

    assert _remaining(plane, project_id) == dict.fromkeys(
        [*_CHILD_TABLES, "projects", "phase_runs", "task_runs"], 0
    )


def test_another_projects_rows_survive(plane: SqliteControlPlane) -> None:
    """The delete is scoped, not a purge."""

    doomed = _project(plane, "turin")
    kept = _project(plane, "milan")
    seed_completed_workflow(plane, doomed, reuse=True)
    seed_completed_workflow(plane, kept, reuse=True)

    plane.project_config.delete_project(doomed)

    assert _remaining(plane, doomed)["projects"] == 0
    survivors = _remaining(plane, kept)
    assert survivors["projects"] == 1
    assert survivors["workflow_runs"] == 1
    assert survivors["phase_runs"] == 2


def test_delete_if_present_is_idempotent(plane: SqliteControlPlane) -> None:
    """Every stage of a resumable deletion re-runs cleanly. A crash between
    tiers leaves the mirror row already gone, and the retry must not raise."""

    project_id = _project(plane)
    seed_completed_workflow(plane, project_id, reuse=True)

    assert plane.project_config.delete_project_if_present(project_id) is True
    assert plane.project_config.delete_project_if_present(project_id) is False


def test_delete_project_still_raises_for_an_unknown_project(
    plane: SqliteControlPlane,
) -> None:
    """The port contract is unchanged — only the ``_if_present`` variant is
    permissive, so existing callers keep their 404."""

    from ghsci.storage.interfaces.project_config import UnknownProjectError

    with pytest.raises(UnknownProjectError):
        plane.project_config.delete_project(str(uuid4()))


def test_an_output_reused_across_projects_refuses_deletion(
    plane: SqliteControlPlane,
) -> None:
    """Reuse is resolved within one project by construction. If that ever
    stops being true, deleting this project would strand the neighbour's phase
    run — refuse rather than corrupt it."""

    doomed = _project(plane, "turin")
    other = _project(plane, "milan")
    doomed_ids = seed_completed_workflow(plane, doomed)
    other_ids = seed_completed_workflow(plane, other)
    _con(plane).execute(
        "UPDATE phase_runs SET reused_output_id = ? WHERE id = ?",
        (doomed_ids["output"], other_ids["phase_b"]),
    )
    _con(plane).commit()

    with pytest.raises(ProjectInUseError):
        plane.project_config.delete_project(doomed)


def test_factory_reset_purges_the_control_plane(plane: SqliteControlPlane) -> None:
    """``purge_global_state`` with the shapes a used deployment actually holds:
    a reused output (the cycle) and a phase state that is both current and
    stale. The purge used to NULL ``project_phase_state`` pointers first, but
    ``current_output_id`` is NOT NULL and ``invalidated_by_output_id`` is
    CHECK-paired with ``stale_since`` — the deployment's factory reset died on
    that IntegrityError after PostgreSQL had already been emptied."""
    first = _project(plane, codename="turin")
    second = _project(plane, codename="parma")
    seed_completed_workflow(plane, first, reuse=True)
    seed_completed_workflow(plane, second, stale=True)

    plane.purge_global_state()

    for project_id in (first, second):
        assert _remaining(plane, project_id) == dict.fromkeys(
            [*_CHILD_TABLES, "projects", "phase_runs", "task_runs"], 0
        )
    (migrations,) = _con(plane).execute("SELECT count(*) FROM _migration").fetchone()
    assert migrations > 0
