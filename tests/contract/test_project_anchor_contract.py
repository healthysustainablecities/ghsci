"""``ProjectAnchor.ensure`` gives the Postgres edition the ``projects`` row its
foreign keys, partitions and row-level security need. DuckDB's is a no-op."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import ProjectRecord
from tests._support.backends import open_backend, open_project
from tests.contract.test_partition_statistics_contract import _cell_batch

pytestmark = pytest.mark.contract


def _record(pid: ProjectId, owner: str | None = None) -> ProjectRecord:
    return ProjectRecord(
        id=pid,
        codename="contract",
        name="Anchor",
        created_at=datetime.now(UTC),
        owner_id=owner,
    )


def test_ensure_is_idempotent_and_follows_the_owner(
    backend_kind: str, tmp_path: Path
) -> None:
    with open_backend(backend_kind, tmp_path) as b:
        pid = ProjectId(uuid4())
        owner_a, owner_b = str(uuid4()), str(uuid4())
        b.project_anchor.ensure(_record(pid, owner_a))
        b.project_anchor.ensure(_record(pid, owner_a))
        b.project_anchor.ensure(_record(pid, owner_b))
        if backend_kind != "postgres":
            return
        with b._connections.connection() as conn:  # noqa: SLF001 - contract probe
            rows = conn.execute(
                "SELECT owner_id FROM projects WHERE id = %s", (pid,)
            ).fetchall()
        assert rows == [(owner_b,)]


def test_an_ensured_project_takes_data_rows(backend_kind: str, tmp_path: Path) -> None:
    if backend_kind != "postgres":
        pytest.skip("partitions are a Postgres-edition concern")
    with open_backend(backend_kind, tmp_path) as b:
        pid = ProjectId(uuid4())
        b.project_anchor.ensure(_record(pid))
        # The control plane holds the row, so any partition here came from ensure.
        handle = open_project(b, pid).backend
        handle.apply_curated_write_batch(_cell_batch(handle, 1))
        with handle._connections.connection() as conn:  # noqa: SLF001
            (table,) = conn.execute(
                "SELECT tableoid::regclass::text FROM feature WHERE project_id = %s",
                (pid,),
            ).fetchone()
        assert table.endswith(f"feature_p{str(pid).replace('-', '')}")


def test_the_anchor_holds_only_identity_and_owner(
    backend_kind: str, tmp_path: Path
) -> None:
    if backend_kind != "postgres":
        pytest.skip("the anchor is a Postgres-edition table")
    with open_backend(backend_kind, tmp_path) as b:
        with b._connections.connection() as conn:  # noqa: SLF001 - contract probe
            rows = conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = 'projects'"
            ).fetchall()
    assert {r[0] for r in rows} == {"id", "owner_id", "created_at"}


def test_a_reused_codename_never_blocks_an_anchor(
    backend_kind: str, tmp_path: Path
) -> None:
    if backend_kind != "postgres":
        pytest.skip("the anchor is a Postgres-edition table")
    with open_backend(backend_kind, tmp_path) as b:
        owner, new_owner = str(uuid4()), str(uuid4())
        first, second = ProjectId(uuid4()), ProjectId(uuid4())
        # `_record` gives every project the same codename.
        for pid in (first, second):
            b.project_anchor.ensure(_record(pid, owner))
        b.project_anchor.ensure(_record(first, new_owner))
        with b._connections.connection() as conn:  # noqa: SLF001 - contract probe
            rows = conn.execute(
                "SELECT id, owner_id FROM projects WHERE id = ANY(%s) ORDER BY id",
                ([first, second],),
            ).fetchall()
    assert sorted(rows) == sorted([(first, new_owner), (second, owner)])
