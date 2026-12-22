"""Tier 5 — a published run says what it was made from, and keeps saying it.

Driven through the workflow API with stub loaders and real indicators. The
question a reader asks a year later is walked as they would: from the report to
the results it prints, to the data preparation behind them, to its inputs.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci._hashing import canonical_digest
from ghsci.storage.errors import DbLockedError
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.cache_catalog import ProjectSourcePin
from ghsci.storage.interfaces.workflow import PhaseOutputRow
from ghsci.storage.sqlite._serde import to_timestamp_text
from tests.e2e.conftest import _install_stub_resolver, phase_of, run_workflow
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
    tools = _record(prepared)["software"]
    assert all(tools[entry["software"]]["osmium-tool"] for entry in inputs.values())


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


@pytest.mark.parametrize("error", [DbLockedError("busy"), RuntimeError("dropped")])
def test_a_passing_database_problem_does_not_cost_the_record(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain: Any,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    from ghsci.storage.duckdb.ingestion_run import DuckdbIngestionRunRepository

    read = DuckdbIngestionRunRepository.list_by_phase_run
    # A lock outlasts the short retry and is waited for by publication itself.
    failures = [error] * (4 if isinstance(error, DbLockedError) else 1)

    def flaky(self: Any, phase_run_id: Any) -> Any:
        if failures:
            raise failures.pop()
        return read(self, phase_run_id)

    monkeypatch.setattr(DuckdbIngestionRunRepository, "list_by_phase_run", flaky)
    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path)
    assert not failures
    assert _record(_output(workflow_client, pid, "data_preparation"))["inputs"]


def test_a_partly_failed_run_is_linked_to_the_data_it_used(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It serves its own results, and data prepared since are not theirs."""
    from ghsci.orchestration.orchestrator import Orchestrator

    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path, metric_crs=None)
    prepared = _output(workflow_client, pid, "data_preparation")
    assert run_workflow(workflow_client, pid, **_REFRESH)["status"] == "succeeded"
    newer = _output(workflow_client, pid, "data_preparation")
    seed_population(workflow_client, pid)
    dispatch = Orchestrator._dispatch_indicators

    def one_failed_while_data_moved(self: Any, *args: Any) -> Any:
        sets, _failed, cancelled = dispatch(self, *args)
        # As if a run beside this one had published them just now.
        workflow_client.app.state.control_plane.phase_output._con.execute(  # type: ignore[attr-defined]
            "UPDATE phase_outputs SET created_at = ? WHERE id = ?",
            (to_timestamp_text(datetime.now(UTC)), newer.id),
        )
        return sets, True, cancelled

    monkeypatch.setattr(
        Orchestrator, "_dispatch_indicators", one_failed_while_data_moved
    )
    assert run_workflow(workflow_client, pid, **_INDICATORS)["status"] == "succeeded"

    output = _output(workflow_client, pid, "indicator_computation")
    assert _output(workflow_client, pid, "data_preparation").id == newer.id
    assert _record(output)["results"]
    assert output.upstream_output_ids_json == [prepared.id]
    assert _record(output)["data_preparation"]["phase_output_id"] == prepared.id


@pytest.fixture
def optional_grid_chain(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    yield from _install_stub_resolver(monkeypatch, failing=False, optional=True)


def test_a_layer_kept_from_an_earlier_run_is_recorded_as_such(
    workflow_client: TestClient,
    tmp_path: Path,
    optional_grid_chain: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An optional loader fails, its earlier layer stays, and indicators read it."""
    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path)
    before = _record(_output(workflow_client, pid, "data_preparation"))
    (made,) = [e for e in before["inputs"] if e["role"] == "grid_cells"]
    assert made["carried_over"] is False

    def boom(self: Any, ctx: Any, upstreams: Any) -> Any:
        raise RuntimeError("the provider is down")

    args = optional_grid_chain["args"]
    monkeypatch.setattr(args["loader_classes"][1], "derive", boom)
    # Other settings, or the run before would be reused and nothing would fail.
    args["params_by_role"]["grid_cells"] = {"changed": True}
    for _ in range(2):
        assert run_workflow(workflow_client, pid, **_REFRESH)["status"] == "succeeded"
        after = _record(_output(workflow_client, pid, "data_preparation"))
        inputs = {entry["role"]: entry for entry in after["inputs"]}
        assert inputs["region"]["carried_over"] is False
        assert inputs["grid_cells"] == {**made, "carried_over": True}
        assert after["software"][made["software"]]
