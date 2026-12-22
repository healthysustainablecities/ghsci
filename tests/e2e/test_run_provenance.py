"""Tier 5 — a published run says what it was made from, and keeps saying it.

Driven through the workflow API with stub loaders and real indicators. The
question a reader asks a year later is walked as they would: from the report to
the results it prints, to the data preparation behind them, to its inputs.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci._hashing import canonical_digest
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.cache_catalog import ProjectSourcePin
from ghsci.storage.interfaces.workflow import PhaseOutputRow
from tests.e2e.conftest import phase_of, run_workflow
from tests.e2e.test_indicator_run_endpoint import (
    _INDICATORS,
    _ingest,
    seed_population,
)
from tests.e2e.test_report_phase import _REPORTS

pytestmark = pytest.mark.e2e

_REFRESH = {
    "scope": "phase_only",
    "start_phase": "data_preparation",
    "target_phase": "data_preparation",
    "recompute_policy": "always",
}


def _output(client: TestClient, pid: str, phase_key: str) -> PhaseOutputRow:
    outputs = client.app.state.control_plane.phase_output  # type: ignore[attr-defined]
    current = outputs.get_current(pid, "", phase_key)
    output = outputs.get_output(current.current_output_id)
    assert output is not None
    return output


def _record(output: PhaseOutputRow) -> dict[str, Any]:
    assert output.artifact_manifest_json is not None
    record: dict[str, Any] = output.artifact_manifest_json["provenance"]
    return record


def _pin(client: TestClient, pid: str, identity: str) -> None:
    client.app.state.control_plane.cache_catalog.pin_project_source(  # type: ignore[attr-defined]
        ProjectSourcePin(
            project_id=pid,
            loader_role="region",
            source_part="",
            provider="stub",
            source_key="selector",
            identity_sha256=identity,
            selected_at=datetime.now(UTC),
            content_sha256=identity,
            resolved_json=f'{{"identity_sha256": "{identity}", "source_uri": "u"}}',
        )
    )


def test_a_report_leads_to_the_inputs_it_was_made_from(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path, metric_crs=None)
    seed_population(workflow_client, pid)
    assert run_workflow(workflow_client, pid, **_INDICATORS)["status"] == "succeeded"
    state = run_workflow(workflow_client, pid, timeout_s=60, **_REPORTS)
    assert state["status"] == "succeeded", state

    project = workflow_client.app.state.backend.open_project_backend(  # type: ignore[attr-defined]
        ProjectId(UUID(pid))
    )
    (report,) = project.report_run.list_runs(status="succeeded")

    results = _output(workflow_client, pid, "indicator_computation")
    assert report.sources_json["results"] == {
        "phase_output_id": results.id,
        "phase_run_id": results.phase_run_id,
        "sha256": canonical_digest(_record(results)),
    }
    computed = _record(results)
    assert computed["results"]
    for entry in computed["results"].values():
        assert entry["code"] and computed["software"][entry["software"]]["numpy"]

    prepared = _output(workflow_client, pid, "data_preparation")
    assert results.upstream_output_ids_json == [prepared.id]
    assert computed["data_preparation"] == {
        "phase_output_id": prepared.id,
        "phase_run_id": prepared.phase_run_id,
        "sha256": canonical_digest(_record(prepared)),
    }
    inputs = {entry["role"]: entry for entry in _record(prepared)["inputs"]}
    assert set(inputs) == {
        cls.__loader_spec__.integration_role
        for cls in stub_apply_chain["args"]["loader_classes"]
    }
    assert _record(prepared)["software"]["osmium-tool"]


def test_an_earlier_record_survives_a_later_run_and_a_moved_pin(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """The pins and the ingestion runs follow the newest run; the record does not."""
    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path)
    _pin(workflow_client, pid, "a" * 64)
    first = run_workflow(workflow_client, pid, **_REFRESH)
    assert first["status"] == "succeeded"
    before = _output(workflow_client, pid, "data_preparation")
    assert phase_of(first, "data_preparation")["id"] == before.phase_run_id

    _pin(workflow_client, pid, "b" * 64)
    assert run_workflow(workflow_client, pid, **_REFRESH)["status"] == "succeeded"

    def region_source(output: PhaseOutputRow) -> str:
        entries = {entry["role"]: entry for entry in _record(output)["inputs"]}
        identity: str = entries["region"]["sources"][""]["identity_sha256"]
        return identity

    after = _output(workflow_client, pid, "data_preparation")
    assert after.id != before.id
    assert region_source(after) == "b" * 64
    kept = workflow_client.app.state.control_plane.phase_output.get_output(before.id)  # type: ignore[attr-defined]
    assert region_source(kept) == "a" * 64
    assert kept.artifact_manifest_json == before.artifact_manifest_json


def test_results_are_published_when_their_record_cannot_be_written(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hours of computing are not lost to a failed description, and the output
    does not pretend to have one."""

    def unreadable(self: Any, phase_run_id: Any) -> Any:
        raise RuntimeError("no runs")

    monkeypatch.setattr(
        "ghsci.storage.duckdb.ingestion_run."
        "DuckdbIngestionRunRepository.list_by_phase_run",
        unreadable,
    )
    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path)
    manifest = _output(workflow_client, pid, "data_preparation").artifact_manifest_json
    assert manifest is not None
    assert "files" in manifest and "provenance" not in manifest
