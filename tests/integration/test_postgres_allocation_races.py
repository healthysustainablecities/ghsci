"""Concurrent snapshot-version and codename allocation, against real threads.

The contract tier is single-threaded conformance; these races only exist under
concurrent writers, which only the Postgres adapter admits. Before the fixes,
N concurrent `create_snapshot` calls with distinct hashes could allocate
duplicate `config_version`s (nothing constrained the column), and N concurrent
creations sharing a default codename raced `free_codename`'s read-then-insert
into an unhandled `UniqueViolation`.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.storage.ids import ProjectId, new_row_id  # noqa: E402
from ghsci.testing import make_project_config  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402

_N = 8


@pytest.fixture
def backend(tmp_path: Any) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_race_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(dsn=dsn, schema=schema, max_size=_N)
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def test_concurrent_snapshots_allocate_distinct_dense_versions(
    backend: Any,
) -> None:
    pid = ProjectId(new_row_id())
    base = make_project_config(codename=f"race-{str(pid)[-12:]}")
    backend.project_config.save_intent(pid, base)

    def snapshot(i: int) -> int:
        config = base.model_copy(update={"name": f"variant {i}"})
        row = backend.project_config.create_snapshot(
            pid, config, source="api", code_version=f"v{i}"
        )
        return int(row.config_version)

    with ThreadPoolExecutor(max_workers=_N) as pool:
        versions = sorted(pool.map(snapshot, range(_N)))

    # Distinct AND dense: a permutation of 1..N, not merely non-colliding.
    assert versions == list(range(1, _N + 1))


def test_concurrent_default_codename_creations_all_succeed(backend: Any) -> None:
    owner = "0" * 36

    def create(i: int) -> str:
        pid = ProjectId(new_row_id())
        record = backend.project_config.save_draft(
            pid,
            name=f"blank {i}",
            codename="untitled",
            config={"codename": "untitled"},
            create_if_absent=True,
            owner_id=owner,
        )
        return str(record.codename)

    with ThreadPoolExecutor(max_workers=_N) as pool:
        codenames = list(pool.map(create, range(_N)))

    assert len(set(codenames)) == _N, codenames
    assert "untitled" in codenames


def test_a_non_codename_unique_violation_propagates_untranslated(
    backend: Any,
) -> None:
    """Only the codename index means "pick another name". A duplicate project
    id is a different error and must not be dressed up as a 409 codename
    conflict — that translation would tell the caller to rename when the real
    problem is a replayed id."""
    from psycopg.errors import UniqueViolation

    from ghsci.storage.interfaces.project_config import TemplateOrigin

    pid = ProjectId(new_row_id())
    origin = TemplateOrigin(
        template_id="t",
        template_version="v1",
        template_hash="h",
        idempotency_key=f"k-{pid}",
        request_fingerprint="fp",
    )
    backend.project_config.create_from_template(
        pid,
        name="one",
        codename="origin-a",
        config={"codename": "origin-a"},
        owner_id="1" * 36,
        origin=origin,
    )
    second = TemplateOrigin(
        template_id="t",
        template_version="v1",
        template_hash="h",
        idempotency_key=f"k2-{pid}",
        request_fingerprint="fp",
    )
    with pytest.raises(UniqueViolation) as exc:
        backend.project_config.create_from_template(
            pid,  # same id, different codename: the PRIMARY KEY collides
            name="two",
            codename="origin-b",
            config={"codename": "origin-b"},
            owner_id="1" * 36,
            origin=second,
        )
    assert exc.value.diag.constraint_name == "projects_pkey"
