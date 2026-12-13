"""The global store's projects reach the control plane once (spec D7).

The global store is seeded with raw SQL, not its ``ProjectConfigRepository``:
that repository is deleted later in the plan and these tests must outlive it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage import project_import
from ghsci.storage.manager import StorageManager
from ghsci.storage.project_import import import_global_projects
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.storage.sqlite.transaction import atomic
from tests._support.backends import open_backend

EDITIONS = ("duckdb", "postgres")

OWNER = str(uuid4())
A = str(uuid4())
B = str(uuid4())
SNAP_1 = str(uuid4())
SNAP_2 = str(uuid4())


def _seed_global(backend: Any, kind: str, sql: str, params: tuple[Any, ...]) -> None:
    if kind == "duckdb":
        backend._global_con.execute(sql, list(params))
        return
    with backend.unit_of_work(), backend._connections.connection() as conn:
        conn.execute(sql.replace("?", "%s"), params)


def _seed_project(
    backend: Any,
    kind: str,
    project_id: str,
    codename: str,
    *,
    owner_id: str | None = None,
    draft: str | None = None,
    origin: tuple[str, str, str, str, str] | None = None,
) -> None:
    o = origin or (None, None, None, None, None)
    _seed_global(
        backend,
        kind,
        "INSERT INTO projects (id, codename, name, created_at, owner_id, "
        "draft_config_json, origin_template_id, origin_template_version, "
        "origin_template_hash, creation_idempotency_key, "
        "creation_request_fingerprint) "
        "VALUES (?, ?, ?, '2026-01-02 03:04:05', ?, ?, ?, ?, ?, ?, ?)",
        (project_id, codename, codename.upper(), owner_id, draft, *o),
    )


def _seed_snapshot(
    backend: Any, kind: str, snapshot_id: str, project_id: str, version: int
) -> None:
    _seed_global(
        backend,
        kind,
        "INSERT INTO project_config_snapshot (id, project_id, config_version, "
        "config_hash, config_json, resolved_sources_json, source, code_version, "
        "created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?, '{}', 'api', 'test', NULL, '2026-01-02 03:04:05')",
        (snapshot_id, project_id, version, f"hash-{version}", f'{{"v": {version}}}'),
    )


def _seed_two_projects(backend: Any, kind: str) -> None:
    _seed_project(
        backend,
        kind,
        A,
        "alpha",
        owner_id=OWNER,
        draft='{"codename": "alpha", "name": "ALPHA"}',
        origin=("tpl", "1.0", "tpl-hash", "key-1", "fp-1"),
    )
    _seed_snapshot(backend, kind, SNAP_1, A, 1)
    _seed_snapshot(backend, kind, SNAP_2, A, 2)
    _seed_project(backend, kind, B, "beta")


def _plane_project(plane: SqliteControlPlane, project_id: str) -> dict[str, Any] | None:
    row = plane._con.execute(  # noqa: SLF001 - asserting stored columns
        "SELECT * FROM projects WHERE id = ?", (project_id,)
    ).fetchone()
    return None if row is None else dict(row)


def _plane_dump(plane: SqliteControlPlane) -> list[tuple[Any, ...]]:
    con = plane._con  # noqa: SLF001
    return [
        tuple(r)
        for table in ("projects", "project_config_snapshot", "control_plane_import")
        for r in con.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()  # noqa: S608
    ]


def _plane_insert(
    plane: SqliteControlPlane, project_id: str, codename: str, **cols: Any
) -> None:
    columns = {
        "id": project_id,
        "codename": codename,
        "name": codename,
        "created_at": "2025-01-01T00:00:00.000000+00:00",
        **cols,
    }
    con = plane._con  # noqa: SLF001
    with atomic(con):
        con.execute(
            f"INSERT INTO projects ({', '.join(columns)}) "  # noqa: S608
            f"VALUES ({', '.join('?' for _ in columns)})",
            tuple(columns.values()),
        )


@pytest.fixture(params=EDITIONS)
def edition(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    with open_backend(request.param, tmp_path) as backend:
        plane = SqliteControlPlane(tmp_path / "global.sqlite")
        try:
            yield request.param, backend, plane
        finally:
            plane.close()


def test_every_global_project_and_snapshot_reaches_the_plane(edition: Any) -> None:
    kind, backend, plane = edition
    _seed_two_projects(backend, kind)

    assert import_global_projects(backend, plane) == 2

    a = _plane_project(plane, A)
    assert a is not None
    assert (a["owner_id"], a["codename"], a["name"]) == (OWNER, "alpha", "ALPHA")
    assert (
        a["origin_template_id"],
        a["origin_template_version"],
        a["origin_template_hash"],
        a["creation_idempotency_key"],
        a["creation_request_fingerprint"],
    ) == ("tpl", "1.0", "tpl-hash", "key-1", "fp-1")
    assert plane.project_config.get_draft(A)["codename"] == "alpha"
    assert {str(s.id) for s in plane.project_config.list_snapshots(A)} == {
        SNAP_1,
        SNAP_2,
    }
    b = _plane_project(plane, B)
    assert b is not None
    assert (b["owner_id"], b["codename"], b["draft_config_json"]) == (
        None,
        "beta",
        None,
    )
    assert b["origin_template_id"] is None


def test_a_mirrored_project_takes_the_global_values(edition: Any) -> None:
    kind, backend, plane = edition
    _seed_two_projects(backend, kind)
    _plane_insert(plane, A, "alpha", draft_config_json='{"codename":"old"}')

    import_global_projects(backend, plane)

    a = _plane_project(plane, A)
    assert a is not None
    assert a["owner_id"] == OWNER
    assert plane.project_config.get_draft(A)["codename"] == "alpha"


def test_a_plane_row_without_a_global_project_is_removed(edition: Any) -> None:
    kind, backend, plane = edition
    _seed_two_projects(backend, kind)
    leftover = str(uuid4())
    _plane_insert(plane, leftover, "gone")

    import_global_projects(backend, plane)

    assert _plane_project(plane, leftover) is None


def test_unowned_codenames_that_swap_do_not_collide(edition: Any) -> None:
    kind, backend, plane = edition
    _seed_project(backend, kind, A, "x")
    _seed_project(backend, kind, B, "x_2")
    _plane_insert(plane, A, "x_2")
    _plane_insert(plane, B, "x")

    assert import_global_projects(backend, plane) == 2

    assert _plane_project(plane, A)["codename"] == "x"  # type: ignore[index]
    assert _plane_project(plane, B)["codename"] == "x_2"  # type: ignore[index]


def test_the_import_runs_once(edition: Any) -> None:
    kind, backend, plane = edition
    _seed_two_projects(backend, kind)
    assert import_global_projects(backend, plane) == 2
    before = _plane_dump(plane)

    _seed_project(backend, kind, str(uuid4()), "late")
    assert import_global_projects(backend, plane) == 0

    assert _plane_dump(plane) == before


def test_a_failed_import_changes_nothing_and_raises(
    edition: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    kind, backend, plane = edition
    _seed_two_projects(backend, kind)
    _plane_insert(plane, A, "alpha", draft_config_json='{"codename":"old"}')
    before = _plane_dump(plane)

    good = backend.export_projects()
    # Exports come in id order and the ids are random: find the one with snapshots.
    with_snapshots = next(e for e in good if e.snapshots)
    bad_snapshot = with_snapshots.snapshots[0].model_copy(
        update={"id": uuid4(), "project_id": uuid4()}
    )
    broken = [*good[:-1], good[-1].model_copy(update={"snapshots": [bad_snapshot]})]
    monkeypatch.setattr(backend, "export_projects", lambda: broken)

    with pytest.raises(Exception, match="FOREIGN KEY constraint failed"):
        import_global_projects(backend, plane)
    assert _plane_dump(plane) == before

    monkeypatch.undo()
    assert import_global_projects(backend, plane) == 2
    assert _plane_project(plane, B) is not None
    assert plane.project_config.get_draft(A)["codename"] == "alpha"


def test_a_process_that_waited_on_a_concurrent_import_does_nothing(
    edition: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kind, backend, plane = edition
    _seed_two_projects(backend, kind)
    second = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        assert import_global_projects(backend, plane) == 2
        before = _plane_dump(plane)

        # The second process passed its unlocked check before the first
        # committed; under the write lock it must find the marker and stop,
        # without reading a now-stale export.
        real = project_import.global_projects_imported
        answers = [False]
        monkeypatch.setattr(
            project_import,
            "global_projects_imported",
            lambda p: answers.pop() if answers else real(p),
        )

        def stale_export() -> list[Any]:
            raise AssertionError("exported outside the write lock")

        monkeypatch.setattr(backend, "export_projects", stale_export)

        assert import_global_projects(backend, second) == 0
        assert _plane_dump(plane) == before
    finally:
        second.close()


def test_a_snapshot_collision_names_the_project_and_snapshot(edition: Any) -> None:
    kind, backend, plane = edition
    _seed_two_projects(backend, kind)
    _plane_insert(plane, A, "alpha")
    con = plane._con  # noqa: SLF001
    with atomic(con):
        con.execute(
            "INSERT INTO project_config_snapshot (id, project_id, config_version, "
            "config_hash, config_json, resolved_sources_json, source, code_version, "
            "created_at) VALUES (?, ?, 1, 'hash-1', '{}', '{}', 'api', 'test', "
            "'2025-01-01T00:00:00.000000+00:00')",
            (str(uuid4()), A),
        )

    with pytest.raises(Exception, match="UNIQUE constraint failed") as caught:
        import_global_projects(backend, plane)

    assert caught.value.__notes__ == [f"importing snapshot {SNAP_1} of project {A}"]


def test_opening_the_plane_imports(tmp_path: Path) -> None:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    with open_backend("duckdb", tmp_path) as backend:
        _seed_two_projects(backend, "duckdb")

    manager = StorageManager(deployment=deployment)
    try:
        assert _plane_project(manager.open_control_plane(), A) is not None
    finally:
        manager.close_control_plane()
        manager.open_global_backend().close()

    # Imported: a later process must not touch the global store at all.
    second = StorageManager(deployment=deployment)
    try:
        second.open_control_plane()
        assert second._global_backend is None  # noqa: SLF001
    finally:
        second.close_control_plane()
