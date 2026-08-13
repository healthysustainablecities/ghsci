"""Tier 4 — owner-scoped codename uniqueness, on both engines.

The two tiers enforce one rule with different mechanisms, because DuckDB 1.5.5
rejects partial indexes outright. Both are asserted here, including the case
that motivated the change: two users may hold ``las-palmas``, and neither is
renamed over a project they cannot see.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.sqlite._serde import to_timestamp_text
from ghsci.storage.sqlite.backend import SqliteControlPlane

_ALICE = str(uuid.uuid4())
_BOB = str(uuid.uuid4())


@pytest.fixture
def control(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        yield plane
    finally:
        plane.close()


@pytest.fixture
def duck(tmp_path: Path) -> Iterator[DuckdbBackend]:
    backend = DuckdbBackend(
        DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
    )
    try:
        yield backend
    finally:
        backend.close()


def _insert_sqlite(
    plane: SqliteControlPlane,
    *,
    owner: str | None,
    codename: str,
    key: str | None = None,
) -> str:
    project_id = str(uuid.uuid4())
    plane._con.execute(  # noqa: SLF001 — asserting on the schema itself
        "INSERT INTO projects (id, codename, name, created_at, owner_id,"
        " creation_idempotency_key) VALUES (?, ?, ?, ?, ?, ?)",
        (
            project_id,
            codename,
            codename.title(),
            to_timestamp_text(datetime.now(UTC)),
            owner,
            key,
        ),
    )
    return project_id


def _insert_duckdb(
    backend: DuckdbBackend, *, owner: str | None, codename: str, key: str | None = None
) -> None:
    backend._global_con.execute(  # noqa: SLF001 — asserting on the schema itself
        "INSERT INTO projects (id, codename, name, owner_id,"
        " creation_idempotency_key) VALUES (?, ?, ?, ?, ?)",
        [str(uuid.uuid4()), codename, "n", owner, key],
    )


@pytest.mark.integration
def test_sqlite_scopes_codenames_to_their_owner(control: SqliteControlPlane) -> None:
    _insert_sqlite(control, owner=_ALICE, codename="las-palmas")

    # The whole point of the change.
    _insert_sqlite(control, owner=_BOB, codename="las-palmas")

    with pytest.raises(sqlite3.IntegrityError):
        _insert_sqlite(control, owner=_ALICE, codename="las-palmas")


@pytest.mark.integration
def test_sqlite_still_keeps_unowned_codenames_unique(
    control: SqliteControlPlane,
) -> None:
    """The NULL trap. SQL NULLs do not compare equal, so a single
    ``UNIQUE(owner_id, codename)`` would have let two legacy rows collide."""

    _insert_sqlite(control, owner=None, codename="legacy-example")

    with pytest.raises(sqlite3.IntegrityError):
        _insert_sqlite(control, owner=None, codename="legacy-example")


@pytest.mark.integration
def test_sqlite_idempotency_key_is_per_owner_and_optional(
    control: SqliteControlPlane,
) -> None:
    _insert_sqlite(control, owner=_ALICE, codename="a", key="key-1")
    # Projects created by any other route carry no key, and there may be many.
    _insert_sqlite(control, owner=_ALICE, codename="b")
    _insert_sqlite(control, owner=_ALICE, codename="c")
    # Scoped per owner.
    _insert_sqlite(control, owner=_BOB, codename="d", key="key-1")

    with pytest.raises(sqlite3.IntegrityError):
        _insert_sqlite(control, owner=_ALICE, codename="e", key="key-1")


@pytest.mark.integration
def test_sqlite_cascade_survives_the_codename_change(
    control: SqliteControlPlane,
) -> None:
    """Dropping the table-level UNIQUE must not have disturbed the foreign keys
    every child hangs off — project deletion depends on that cascade."""

    project_id = _insert_sqlite(control, owner=_ALICE, codename="las-palmas")
    now = to_timestamp_text(datetime.now(UTC))
    control._con.execute(  # noqa: SLF001
        "INSERT INTO workflow_runs (id, project_id, scenario_key, scope, target_phase,"
        " status, workflow_definition_json, workflow_definition_hash, created_by,"
        " code_version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(uuid.uuid4()),
            project_id,
            "",
            "required",
            "indicator_computation",
            "succeeded",
            "{}",
            "hash",
            "tester",
            "test",
            now,
        ),
    )

    control._con.execute("DELETE FROM projects WHERE id = ?", (project_id,))  # noqa: SLF001

    assert (
        control._con.execute(  # noqa: SLF001
            "SELECT count(*) AS n FROM workflow_runs"
        ).fetchone()["n"]
        == 0
    )
    assert control.integrity_check() == []


@pytest.mark.integration
def test_duckdb_enforces_the_same_rule_through_an_expression_index(
    duck: DuckdbBackend,
) -> None:
    """DuckDB 1.5.5 raises ``NotImplementedException`` for a partial index, so
    the authoritative tier folds unowned rows into a ``''`` namespace instead."""

    with pytest.raises(duckdb.NotImplementedException):
        duck._global_con.execute(  # noqa: SLF001
            "CREATE UNIQUE INDEX ux_probe ON projects(owner_id, codename) "
            "WHERE owner_id IS NOT NULL"
        )

    _insert_duckdb(duck, owner=_ALICE, codename="las-palmas")
    _insert_duckdb(duck, owner=_BOB, codename="las-palmas")
    _insert_duckdb(duck, owner=None, codename="legacy-example")

    for owner, codename in ((_ALICE, "las-palmas"), (None, "legacy-example")):
        with pytest.raises(duckdb.ConstraintException):
            _insert_duckdb(duck, owner=owner, codename=codename)


@pytest.mark.integration
def test_duckdb_refuses_an_owner_id_that_could_impersonate_the_sentinel(
    duck: DuckdbBackend,
) -> None:
    """``COALESCE(owner_id, '')`` means an empty-string owner would occupy the
    slot a genuine unowned row needs, and the first writer would win. The
    length CHECK makes that unrepresentable rather than merely unlikely."""

    with pytest.raises(duckdb.ConstraintException):
        _insert_duckdb(duck, owner="", codename="anything")
    with pytest.raises(duckdb.ConstraintException):
        _insert_duckdb(duck, owner="not-a-uuid", codename="anything")


@pytest.mark.integration
def test_duckdb_idempotency_key_is_per_owner_and_optional(duck: DuckdbBackend) -> None:
    _insert_duckdb(duck, owner=_ALICE, codename="a", key="key-1")
    _insert_duckdb(duck, owner=_ALICE, codename="b")
    _insert_duckdb(duck, owner=_ALICE, codename="c")
    _insert_duckdb(duck, owner=_BOB, codename="d", key="key-1")

    with pytest.raises(duckdb.ConstraintException):
        _insert_duckdb(duck, owner=_ALICE, codename="e", key="key-1")
