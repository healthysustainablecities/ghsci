"""Tier 4 — owner-scoped codename uniqueness on the control plane.

Including the case that motivated the change: two users may hold
``las-palmas``, and neither is renamed over a project they cannot see.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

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
