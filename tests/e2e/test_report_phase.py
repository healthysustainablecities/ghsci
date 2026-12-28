"""Tier 5 — the report phase, driven through the workflow API after a stubbed
ingest and a real indicator phase: one PDF per configured language, recorded as
a ``report_run`` and a ``report`` file asset, the phase published, and the PDF
listed by the workspace and downloaded through its own route."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.storage.ids import FileAssetId, ProjectId
from tests.e2e.conftest import phase_of, run_workflow
from tests.e2e.test_indicator_run_endpoint import (
    _INDICATORS,
    _ingest,
    seed_population,
)
from tests.e2e.test_lineage_emission import _emitted_through_terminal

pytestmark = pytest.mark.e2e

_REPORTS = {
    "scope": "phase_only",
    "start_phase": "report_generation",
    "target_phase": "report_generation",
}


def test_a_report_is_rendered_from_the_published_results(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    pid = str(uuid4())
    # the stub chain's region lies at 0.5 deg E; the report projects it into
    # its local UTM zone
    _ingest(workflow_client, pid, tmp_path, metric_crs=None)
    seed_population(workflow_client, pid)
    assert run_workflow(workflow_client, pid, **_INDICATORS)["status"] == "succeeded"

    state = run_workflow(workflow_client, pid, timeout_s=60, **_REPORTS)

    assert state["status"] == "succeeded", state
    tasks = phase_of(state, "report_generation")["tasks"]
    assert [(t["node_ref"], t["status"]) for t in tasks] == [
        ("report.spatial.en", "succeeded")
    ]
    project = workflow_client.app.state.backend.open_project_backend(
        ProjectId(UUID(pid))
    )
    (run,) = project.report_run.list_runs(status="succeeded")
    assert run.language == "en" and run.output_asset_id is not None
    asset = project.file_asset.get(FileAssetId(UUID(run.output_asset_id)))
    assert asset.zone == "report"
    assert (
        Path(unquote(urlparse(asset.storage_uri).path))
        .read_bytes()
        .startswith(b"%PDF-")
    )
    phase_id = phase_of(state, "report_generation")["id"]
    assert [
        (e["eventType"], e["job"]["name"])
        for e in _emitted_through_terminal(tmp_path, phase_id)
        if e["run"]["runId"] == phase_id
    ] == [
        ("START", f"report_generation.{pid}"),
        ("COMPLETE", f"report_generation.{pid}"),
    ]

    reports = workflow_client.get(f"/api/v1/projects/{pid}/workspace").json()["reports"]
    assert reports["status"] == "available"
    (item,) = reports["items"]
    assert (item["report_id"], item["language"], item["format"]) == (
        run.id,
        "en",
        "pdf",
    )
    download = workflow_client.get(item["download_url"])
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/pdf"
    assert download.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert unquote(download.headers["content-disposition"]).endswith(
        "Mini - spatial report - en.pdf"
    )
    assert download.content.startswith(b"%PDF-")
    # not gzipped: the length is the file's, for a download's progress
    assert int(download.headers["content-length"]) == len(download.content)
    # shown in the browser's own viewer: the same file, inline
    view = workflow_client.get(item["view_url"])
    assert view.status_code == 200 and view.content == download.content
    assert view.headers["content-disposition"].startswith("inline;")
    assert download.headers["content-disposition"].startswith("attachment;")
    assert unquote(view.headers["content-disposition"]).endswith(
        "Mini - spatial report - en.pdf"
    )

    # refused: an unknown report, a run naming a file outside the reports, a
    # pruned file
    assert (
        workflow_client.get(f"/api/v1/projects/{pid}/reports/{uuid4()}").status_code
        == 404
    )
    outside = tmp_path / "elsewhere.pdf"
    outside.write_bytes(b"%PDF- not a report")
    forged = project.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="report",
        storage_uri=outside.resolve().as_uri(),
        format="pdf",
    )
    other = run.model_copy(
        update={"id": str(uuid4()), "output_asset_id": str(forged.id)}
    )
    project.report_run.record_run(other)
    assert (
        workflow_client.get(f"/api/v1/projects/{pid}/reports/{other.id}").status_code
        == 404
    )
    pdf = Path(unquote(urlparse(asset.storage_uri).path))
    for owner, expected in ((pid, 200), (uuid4(), 404)):
        moved = tmp_path / "old" / str(owner) / "reports" / pdf.parent.name / pdf.name
        relocated = project.file_asset.register_file_asset(
            source_id=None,
            ingestion_run_id=None,
            zone="report",
            storage_uri=moved.as_uri(),
            format="pdf",
        )
        other = run.model_copy(
            update={"id": str(uuid4()), "output_asset_id": str(relocated.id)}
        )
        project.report_run.record_run(other)
        assert (
            workflow_client.get(
                f"/api/v1/projects/{pid}/reports/{other.id}"
            ).status_code
            == expected
        )
    pdf.unlink()
    assert workflow_client.get(item["download_url"]).status_code == 404
    reports = workflow_client.get(f"/api/v1/projects/{pid}/workspace").json()["reports"]
    assert reports["status"] == "absent" and not reports["items"]


def test_a_project_without_reports_publishes_an_empty_phase(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    from ghsci.settings.reporting import ReportingConfig

    pid = str(uuid4())
    _ingest(
        workflow_client,
        pid,
        tmp_path,
        metric_crs=None,
        reporting=ReportingConfig(templates=[]),
    )
    seed_population(workflow_client, pid)
    assert run_workflow(workflow_client, pid, **_INDICATORS)["status"] == "succeeded"

    state = run_workflow(workflow_client, pid, **_REPORTS)

    # succeeded = published: a refused publication fails the workflow
    assert state["status"] == "succeeded", state
    phase = phase_of(state, "report_generation")
    assert phase["status"] == "succeeded" and phase["tasks"] == []
