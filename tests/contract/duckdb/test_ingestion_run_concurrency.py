"""Tier 3 (duckdb) — concurrency regression for the ingestion_run idempotency
read-modify-write.

Two or more concurrent ``start_ingestion_run`` calls with the same
``idempotency_key`` must resolve to exactly one inserted ``running`` row; the
other(s) raise ``DuplicateIngestionError``. The find→insert gap is closed by
running both inside one ``atomic()`` block (the process-wide serialization lock
is held across the whole critical section). Regression for the P0
check-then-insert race — pre-fix the find ran outside any transaction, so racing
applies could both pass the check and double-insert (the table has no partial
unique index to fall back on — DuckDB v1.5).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import DuplicateIngestionError
from ghsci.storage.ids import ConfigSnapshotId, DataSourceId, ProjectId, RunId

_VALID_CITATION = {
    "title": "GHS-POP",
    "attribution": "© JRC",
    "license": "CC-BY-4.0",
    "citations": ["Schiavina et al., 2023"],
}


@pytest.fixture
def project_backend(tmp_path: Path) -> Iterator[Any]:
    from ghsci.settings import DeploymentConfig
    from ghsci.storage.duckdb import DuckdbBackend

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    backend = DuckdbBackend(deployment)
    try:
        yield backend.open_project_backend(ProjectId(uuid4()))
    finally:
        backend.close()


def _seed_source(backend: Any) -> DataSourceId:
    return backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation=_VALID_CITATION,
    ).id


@pytest.mark.contract
def test_concurrent_start_same_key_inserts_exactly_one(
    project_backend: Any,
) -> None:
    sid = _seed_source(project_backend)
    n = 8
    barrier = threading.Barrier(n)
    lock = threading.Lock()
    wins = 0
    dups = 0
    errors: list[Exception] = []

    def _race() -> None:
        nonlocal wins, dups
        barrier.wait()
        try:
            project_backend.ingestion_run.start_ingestion_run(
                source_id=sid,
                orchestrator="in_process",
                orchestrator_run_id=RunId(uuid4()),
                transformation_step="raw_fetch",
                code_version="abc/0.1.0",
                idempotency_key="race-key",
                source_content_sha256=None,
                parameters_json={},
                config_snapshot_id=ConfigSnapshotId(uuid4()),
            )
        except DuplicateIngestionError:
            with lock:
                dups += 1
        except Exception as exc:  # surface any unexpected race failure
            with lock:
                errors.append(exc)
        else:
            with lock:
                wins += 1

    threads = [threading.Thread(target=_race) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"unexpected errors during concurrent start: {errors!r}"
    assert wins == 1, f"expected exactly one winning insert, got {wins}"
    assert dups == n - 1
    running = project_backend.ingestion_run.list_by_source(sid, status="running")
    assert len(running) == 1
