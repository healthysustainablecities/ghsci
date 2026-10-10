"""Tier 5 — the report phase, driven through the workflow API after a stubbed
ingest and a real indicator phase: one PDF per configured language, recorded as
a ``report_run`` and a ``report`` file asset, and the phase published."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.storage.ids import FileAssetId, ProjectId
from tests.e2e.conftest import phase_of, run_workflow
from tests.e2e.test_indicator_run_endpoint import (
    _INDICATORS,
    _ingest,
    _seed_population_observations,
)
from tests.e2e.test_lineage_emission import _emitted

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
    _seed_population_observations(workflow_client, pid, stub_apply_chain)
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
    assert Path(urlparse(asset.storage_uri).path).read_bytes().startswith(b"%PDF-")
    phase_id = phase_of(state, "report_generation")["id"]
    assert [
        (e["eventType"], e["job"]["name"])
        for e in _emitted(tmp_path)
        if e["run"]["runId"] == phase_id
    ] == [
        ("START", f"report_generation.{pid}"),
        ("COMPLETE", f"report_generation.{pid}"),
    ]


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
    _seed_population_observations(workflow_client, pid, stub_apply_chain)
    assert run_workflow(workflow_client, pid, **_INDICATORS)["status"] == "succeeded"

    state = run_workflow(workflow_client, pid, **_REPORTS)

    # succeeded = published: a refused publication fails the workflow
    assert state["status"] == "succeeded", state
    phase = phase_of(state, "report_generation")
    assert phase["status"] == "succeeded" and phase["tasks"] == []
