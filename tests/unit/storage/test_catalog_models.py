"""Tier 2 — JSON round-trip + strict-mode rejection for catalog-side models."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from ghsci.storage.ids import (
    DataSourceId,
    FileAssetId,
    IngestionRunId,
    ProjectId,
    QuarantineRowId,
    RunId,
)
from ghsci.storage.interfaces import (
    ConfigSnapshot,
    DatasetPresetRow,
    DataSourceRow,
    FileAssetRow,
    IngestionRunRow,
    QuarantineRow,
    QuarantineSummary,
)


def _round_trip(model: BaseModel, cls: type[BaseModel]) -> BaseModel:
    return cls.model_validate_json(model.model_dump_json())


_NOW = datetime.now(UTC)


def _data_source_row() -> DataSourceRow:
    return DataSourceRow(
        id=DataSourceId(uuid4()),
        project_id=ProjectId(uuid4()),
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="ghs_pop_loader",
        preset_id="ghs_pop_2023a",
        title="Global Human Settlement Population",
        citations_json=["Schiavina et al., 2023"],
        attribution="© European Commission JRC",
        license="CC-BY-4.0",
        coverage_temporal_from=date(2020, 1, 1),
        coverage_temporal_to=date(2020, 12, 31),
        created_at=_NOW,
    )


def _ingestion_run_row() -> IngestionRunRow:
    return IngestionRunRow(
        id=IngestionRunId(uuid4()),
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        orchestrator="in_process",
        orchestrator_run_id=RunId(uuid4()),
        transformation_step="raw_fetch",
        code_version="abc123/0.1.0",
        idempotency_key="hash-abc",
        status="running",
        started_at=_NOW,
        config_snapshot_id=ProjectId(uuid4()),  # type: ignore[arg-type]
    )


def _quarantine_row() -> QuarantineRow:
    return QuarantineRow(
        id=QuarantineRowId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        record_kind="feature",
        error_code="geometry_invalid",
        error_detail="self-intersecting polygon",
        created_at=_NOW,
    )


def _file_asset_row() -> FileAssetRow:
    return FileAssetRow(
        id=FileAssetId(uuid4()),
        project_id=ProjectId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        zone="standardized",
        storage_uri="file:///data/projects/p1/standardized/pop.tif",
        format="cog",
        crs="EPSG:6933",
        sha256="0" * 64,
        size_bytes=12345,
        created_at=_NOW,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "factory,cls",
    [
        (_data_source_row, DataSourceRow),
        (_ingestion_run_row, IngestionRunRow),
        (_quarantine_row, QuarantineRow),
        (_file_asset_row, FileAssetRow),
    ],
)
def test_catalog_row_json_round_trip(factory: Any, cls: type[BaseModel]) -> None:
    row = factory()
    rebuilt = _round_trip(row, cls)
    assert rebuilt == row


@pytest.mark.unit
def test_dataset_preset_row_round_trip() -> None:
    row = DatasetPresetRow(
        id="ghs_pop_2023a",
        loader="ghs_pop_loader",
        default_params_json={"resolution_m": 100, "year": 2020},
        metadata_json={"title": "GHS-POP", "license": "CC-BY-4.0"},
        display_order=10,
    )
    assert _round_trip(row, DatasetPresetRow) == row


@pytest.mark.unit
def test_quarantine_summary_round_trip() -> None:
    summary = QuarantineSummary(
        ingestion_run_id=IngestionRunId(uuid4()),
        total_records=42,
        by_error_code={"geometry_invalid": 30, "crs_mismatch": 12},
    )
    assert _round_trip(summary, QuarantineSummary) == summary


@pytest.mark.unit
def test_data_source_row_strict_rejects_unknown_field() -> None:
    payload = _data_source_row().model_dump(mode="json")
    payload["surprise"] = "boom"
    with pytest.raises(ValidationError):
        DataSourceRow.model_validate(payload)


@pytest.mark.unit
def test_ingestion_run_status_is_closed_enum() -> None:
    payload = _ingestion_run_row().model_dump(mode="json")
    payload["status"] = "ghosted"
    with pytest.raises(ValidationError, match="status"):
        IngestionRunRow.model_validate(payload)


@pytest.mark.unit
def test_quarantine_error_code_is_closed_enum() -> None:
    payload = _quarantine_row().model_dump(mode="json")
    payload["error_code"] = "definitely_not_a_real_code"
    with pytest.raises(ValidationError, match="error_code"):
        QuarantineRow.model_validate(payload)


@pytest.mark.unit
def test_config_snapshot_includes_resolved_sources() -> None:
    """The M1 audit fix #1 added `resolved_sources_json`; the model
    must require it so backends can't silently drop the column."""
    snap = ConfigSnapshot(
        id=uuid4(),
        project_id=uuid4(),
        config_version=1,
        config_hash="x" * 64,
        config_json="{}",
        resolved_sources_json="{}",
        source="api",
        code_version="abc/0.1.0",
        created_at=_NOW,
    )
    payload = snap.model_dump(mode="json")
    del payload["resolved_sources_json"]
    with pytest.raises(ValidationError, match="resolved_sources_json"):
        ConfigSnapshot.model_validate(payload)
