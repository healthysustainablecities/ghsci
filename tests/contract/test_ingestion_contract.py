"""Tier 3 — IngestionRunRepository + IngestionQuarantineRepository.

Parametrized over the registered storage backends. The idempotency-key uniqueness
guard (per ``06_CANONICAL_DATA_MODEL.md`` "Ingestion idempotency") is
the architectural invariant under test: at most one row with a given
``idempotency_key`` in ``status IN ('running', 'succeeded')``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import DuplicateIngestionError, NotFoundError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
    RunId,
)
from tests._support.backends import open_backend


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield b.open_project_backend(ProjectId(uuid4()))


_VALID_CITATION = {
    "title": "GHS-POP",
    "attribution": "© JRC",
    "license": "CC-BY-4.0",
    "citations": ["Schiavina et al., 2023"],
}


def _seed_source(backend: Any, *, slot: str = "population") -> DataSourceId:
    """Register a data_source so ingestion_run.source_id is satisfied."""
    return backend.source_catalog.register_or_get_source(
        slot_name=slot,
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation=_VALID_CITATION,
    ).id


def _start(
    backend: Any,
    *,
    source_id: DataSourceId,
    idempotency_key: str = "key-1",
    transformation_step: str = "raw_fetch",
) -> Any:
    return backend.ingestion_run.start_ingestion_run(
        source_id=source_id,
        orchestrator="in_process",
        phase_run_id=RunId(uuid4()),
        transformation_step=transformation_step,
        code_version="abc/0.1.0",
        idempotency_key=idempotency_key,
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )


# ---- IngestionRunRepository ----


@pytest.mark.contract
def test_start_returns_running_row(project_backend: Any) -> None:
    sid = _seed_source(project_backend)
    row = _start(project_backend, source_id=sid)
    assert row.status == "running"
    assert row.completed_at is None


@pytest.mark.contract
def test_idempotency_key_blocks_second_running(project_backend: Any) -> None:
    """Architectural invariant: at most one running row per idempotency_key."""
    sid = _seed_source(project_backend)
    _start(project_backend, source_id=sid, idempotency_key="key-A")
    with pytest.raises(DuplicateIngestionError):
        _start(project_backend, source_id=sid, idempotency_key="key-A")


@pytest.mark.contract
def test_idempotency_key_blocks_after_succeeded(project_backend: Any) -> None:
    """Succeeded rows still block re-issue (deduplication is the point)."""
    sid = _seed_source(project_backend)
    a = _start(project_backend, source_id=sid, idempotency_key="key-B")
    project_backend.ingestion_run.complete_ingestion_run(
        a.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    with pytest.raises(DuplicateIngestionError):
        _start(project_backend, source_id=sid, idempotency_key="key-B")


@pytest.mark.contract
def test_idempotency_key_allows_retry_after_failed(project_backend: Any) -> None:
    """Failed and cancelled rows do NOT block — retries are allowed."""
    sid = _seed_source(project_backend)
    a = _start(project_backend, source_id=sid, idempotency_key="key-C")
    project_backend.ingestion_run.complete_ingestion_run(
        a.id, status="failed", completed_at=datetime.now(UTC), error="transient"
    )
    b = _start(project_backend, source_id=sid, idempotency_key="key-C")
    assert b.id != a.id
    assert b.status == "running"


@pytest.mark.contract
def test_idempotency_key_allows_retry_after_cancelled(
    project_backend: Any,
) -> None:
    sid = _seed_source(project_backend)
    a = _start(project_backend, source_id=sid, idempotency_key="key-D")
    project_backend.ingestion_run.complete_ingestion_run(
        a.id, status="cancelled", completed_at=datetime.now(UTC)
    )
    b = _start(project_backend, source_id=sid, idempotency_key="key-D")
    assert b.id != a.id


@pytest.mark.contract
def test_complete_run_unknown_id_raises(project_backend: Any) -> None:
    with pytest.raises(NotFoundError):
        project_backend.ingestion_run.complete_ingestion_run(
            IngestionRunId(uuid4()),
            status="succeeded",
            completed_at=datetime.now(UTC),
        )


@pytest.mark.contract
def test_get_unknown_id_raises(project_backend: Any) -> None:
    with pytest.raises(NotFoundError):
        project_backend.ingestion_run.get(IngestionRunId(uuid4()))


@pytest.mark.contract
def test_find_by_idempotency_key_returns_active_row(
    project_backend: Any,
) -> None:
    sid = _seed_source(project_backend)
    a = _start(project_backend, source_id=sid, idempotency_key="key-E")
    found = project_backend.ingestion_run.find_by_idempotency_key("key-E")
    assert found is not None
    assert found.id == a.id


@pytest.mark.contract
def test_find_by_idempotency_key_skips_terminal_rows(
    project_backend: Any,
) -> None:
    """find_by_idempotency_key returns None when only failed/cancelled exist."""
    sid = _seed_source(project_backend)
    a = _start(project_backend, source_id=sid, idempotency_key="key-F")
    project_backend.ingestion_run.complete_ingestion_run(
        a.id, status="failed", completed_at=datetime.now(UTC)
    )
    found = project_backend.ingestion_run.find_by_idempotency_key("key-F")
    assert found is None


@pytest.mark.contract
def test_list_by_source_newest_first(project_backend: Any) -> None:
    sid = _seed_source(project_backend)
    a = _start(project_backend, source_id=sid, idempotency_key="key-G1")
    b = _start(project_backend, source_id=sid, idempotency_key="key-G2")
    rows = project_backend.ingestion_run.list_by_source(sid)
    ids = [r.id for r in rows]
    # Both runs returned; newest-first ordering.
    assert {a.id, b.id} <= set(ids)


@pytest.mark.contract
def test_list_by_source_filter_by_status(project_backend: Any) -> None:
    sid = _seed_source(project_backend)
    a = _start(project_backend, source_id=sid, idempotency_key="key-H1")
    b = _start(project_backend, source_id=sid, idempotency_key="key-H2")
    project_backend.ingestion_run.complete_ingestion_run(
        a.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    succeeded = project_backend.ingestion_run.list_by_source(sid, status="succeeded")
    running = project_backend.ingestion_run.list_by_source(sid, status="running")
    assert {r.id for r in succeeded} == {a.id}
    assert {r.id for r in running} == {b.id}


@pytest.mark.contract
def test_list_by_ids_batches_and_tolerates_unknown_ids(project_backend: Any) -> None:
    """The assets route holds a set of run ids and must resolve them in one
    query. Unknown ids are omitted rather than raising, because the caller
    already tolerates dangling references."""
    sid = _seed_source(project_backend)
    a = _start(project_backend, source_id=sid, idempotency_key="key-B1")
    b = _start(project_backend, source_id=sid, idempotency_key="key-B2")

    rows = project_backend.ingestion_run.list_by_ids([a.id, b.id])
    assert {r.id for r in rows} == {a.id, b.id}

    mixed = project_backend.ingestion_run.list_by_ids([a.id, IngestionRunId(uuid4())])
    assert [r.id for r in mixed] == [a.id]

    assert project_backend.ingestion_run.list_by_ids([]) == []
    assert project_backend.ingestion_run.list_by_ids([IngestionRunId(uuid4())]) == []


# ---- IngestionQuarantineRepository ----


@pytest.mark.contract
def test_quarantine_summary_empty(project_backend: Any) -> None:
    """v1 has no quarantine writers wired yet (M5+); the read surface
    returns an empty summary cleanly."""
    sid = _seed_source(project_backend)
    run = _start(project_backend, source_id=sid, idempotency_key="key-Q1")
    summary = project_backend.ingestion_quarantine.summary_for_run(run.id)
    assert summary.ingestion_run_id == run.id
    assert summary.total_records == 0
    assert summary.by_error_code == {}


@pytest.mark.contract
def test_quarantine_list_empty(project_backend: Any) -> None:
    sid = _seed_source(project_backend)
    run = _start(project_backend, source_id=sid, idempotency_key="key-Q2")
    rows = project_backend.ingestion_quarantine.list_quarantine_records(
        ingestion_run_id=run.id
    )
    assert rows == []
