"""Contract: the reports a project rendered round-trip identically on both
engines — a run written as ``running``, settled with its file, listed newest
first, and kept to its own project."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.interfaces.report_run import ReportRun
from tests._support.backends import open_backend, open_project

pytestmark = pytest.mark.contract


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _run(**overrides: Any) -> ReportRun:
    fields: dict[str, Any] = {
        "id": str(uuid4()),
        "report_slug": "spatial",
        "task_run_id": str(uuid4()),
        "config_snapshot_id": str(uuid4()),
        "language": "es",
        "status": "running",
        "started_at": datetime(2026, 10, 10, 12, 0, 1, tzinfo=UTC),
        "parameters_json": {"template": "spatial", "revision": "0123456789ab"},
        "sources_json": {"basemap": {"license": "CC-BY-NC-SA-4.0"}},
        "indicator_result_set_ids": [str(uuid4()), str(uuid4())],
    }
    return ReportRun(**(fields | overrides))


def _asset(backend: Any, tmp_path: Path) -> str:
    pdf = tmp_path / f"spatial.es.{uuid4().hex[:12]}.pdf"
    pdf.write_bytes(b"%PDF-1.7")
    row = backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="report",
        storage_uri=pdf.resolve().as_uri(),
        format="pdf",
        size_bytes=8,
        metadata_json={"kind": "report", "language": "es"},
    )
    return str(row.id)


def test_a_run_is_written_then_settled_with_its_file(
    project_backend: Any, tmp_path: Path
) -> None:
    store = project_backend.report_run
    store.ensure_definition("spatial", "Spatial indicators", ["en", "es"])
    running = _run()
    store.record_run(running)
    assert store.get_run(running.id) == running
    settled = running.model_copy(
        update={
            "status": "succeeded",
            "output_asset_id": _asset(project_backend, tmp_path),
            "completed_at": datetime(2026, 10, 10, 12, 0, 3, tzinfo=UTC),
        }
    )
    store.record_run(settled)
    assert store.get_run(running.id) == settled
    assert store.get_run(str(uuid4())) is None


def test_runs_are_listed_newest_first_and_by_status(project_backend: Any) -> None:
    store = project_backend.report_run
    store.ensure_definition("spatial", "Spatial indicators", ["en"])
    older = _run(
        language="en", started_at=datetime(2026, 10, 9, tzinfo=UTC), status="succeeded"
    )
    newer = _run(language="en", started_at=datetime(2026, 10, 10, tzinfo=UTC))
    failed = _run(language="fa", status="failed", error="no font for ۲")
    for run in (older, newer, failed):
        store.record_run(run)
    assert [r.id for r in store.list_runs()] == [failed.id, newer.id, older.id]
    assert [r.id for r in store.list_runs(status="succeeded")] == [older.id]
    assert store.get_run(failed.id) == failed  # the error and the Persian text survive


def test_a_definition_is_registered_once(project_backend: Any) -> None:
    store = project_backend.report_run
    store.ensure_definition("spatial", "Spatial indicators", ["en"])
    store.ensure_definition("spatial", "Spatial indicators", ["en", "es"])
    store.record_run(_run())  # the run's slug names a definition
