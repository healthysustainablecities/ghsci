"""Tier 2 — JSON round-trip + invariants for indicator/report/scenario/serving."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    FileAssetId,
    IndicatorResultSetId,
    ProjectId,
    ScenarioDeltaId,
    ScenarioId,
    TaskId,
)
from ghsci.storage.interfaces import (
    CatalogManifest,
    IndicatorDefinitionRow,
    IndicatorDependencyRow,
    IndicatorInputRow,
    IndicatorResultRow,
    IndicatorResultSetRow,
    ReportDefinitionRow,
    ReportRunRow,
    Scenario,
    ScenarioDelta,
    ServingComparisonRow,
    ServingFeatureRow,
    ServingIndicatorResultRow,
)
from ghsci.storage.interfaces.scenario import SCENARIO_CHAIN_MAX_DEPTH


def _round_trip(model: BaseModel, cls: type[BaseModel]) -> BaseModel:
    return cls.model_validate_json(model.model_dump_json())


_NOW = datetime.now(UTC)


def _scenario() -> Scenario:
    return Scenario(
        id=ScenarioId(uuid4()),
        project_id=ProjectId(uuid4()),
        name="more_parks",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        created_at=_NOW,
    )


def _scenario_delta() -> ScenarioDelta:
    return ScenarioDelta(
        id=ScenarioDeltaId(uuid4()),
        scenario_id=ScenarioId(uuid4()),
        delta_kind="feature_add",
        target_feature_type_slug="public_open_space",
        target_feature_id=FeatureId(uuid4()),
        payload_json={"geometry": "POLYGON(...)"},
        created_at=_NOW,
    )


def _indicator_def() -> IndicatorDefinitionRow:
    return IndicatorDefinitionRow(
        slug="population_per_sqkm",
        name="Population per square km",
        version="0.1.0",
        status="active",
        computation_kind="direct",
        implementation_ref="ghsci.indicators.population:population_per_sqkm",
        result_grain="grid_cell",
        applies_to=["grid_cell"],
        value_type="numeric",
        unit="people/km^2",
        synced_at=_NOW,
    )


def _indicator_input() -> IndicatorInputRow:
    return IndicatorInputRow(
        indicator_slug="population_per_sqkm",
        input_alias="cells",
        input_kind="feature",
        feature_type_slug="grid_cell",
        cardinality="many",
    )


def _indicator_dep() -> IndicatorDependencyRow:
    return IndicatorDependencyRow(
        indicator_slug="sp_walkability_index",
        depends_on_slug="sp_local_nh_avg_pop_density",
        dependency_role="composite_input",
        weight=0.33,
    )


def _result_set() -> IndicatorResultSetRow:
    return IndicatorResultSetRow(
        id=IndicatorResultSetId(uuid4()),
        indicator_slug="population_per_sqkm",
        task_id=TaskId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="phash",
        input_fingerprint="fphash",
        code_version="abc/0.1.0",
        status="running",
        created_at=_NOW,
    )


def _result_row(**overrides: object) -> IndicatorResultRow:
    base: dict[str, object] = dict(
        result_set_id=IndicatorResultSetId(uuid4()),
        feature_id=FeatureId(uuid4()),
        value_type="numeric",
        value_numeric=1234.5,
        unit="people/km^2",
        computed_at=_NOW,
    )
    base.update(overrides)
    return IndicatorResultRow(**base)  # type: ignore[arg-type]


def _report_def() -> ReportDefinitionRow:
    return ReportDefinitionRow(
        slug="policy_report",
        name="Policy review report",
        category="policy",
        output_kind="pdf",
        languages_supported=["en", "es"],
        synced_at=_NOW,
    )


def _report_run() -> ReportRunRow:
    return ReportRunRow(
        id=uuid4(),  # type: ignore[arg-type]
        report_slug="policy_report",
        project_id=ProjectId(uuid4()),
        task_id=TaskId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        language="en",
        output_asset_id=FileAssetId(uuid4()),
        status="succeeded",
        started_at=_NOW,
        completed_at=_NOW,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "factory,cls",
    [
        (_scenario, Scenario),
        (_scenario_delta, ScenarioDelta),
        (_indicator_def, IndicatorDefinitionRow),
        (_indicator_input, IndicatorInputRow),
        (_indicator_dep, IndicatorDependencyRow),
        (_result_set, IndicatorResultSetRow),
        (_report_def, ReportDefinitionRow),
        (_report_run, ReportRunRow),
    ],
)
def test_round_trip(factory, cls) -> None:  # type: ignore[no-untyped-def]
    row = factory()
    assert _round_trip(row, cls) == row


@pytest.mark.unit
def test_indicator_result_round_trip() -> None:
    row = _result_row()
    assert _round_trip(row, IndicatorResultRow) == row


@pytest.mark.unit
def test_indicator_result_value_invariant() -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        _result_row(value_text="cannot also be set")


@pytest.mark.unit
def test_indicator_result_null_quality_flag_allows_no_value() -> None:
    row = _result_row(value_numeric=None, quality_flag="null")
    assert row.quality_flag == "null"


@pytest.mark.unit
def test_catalog_manifest_round_trip() -> None:
    manifest = CatalogManifest(
        definitions=[_indicator_def()],
        inputs=[_indicator_input()],
        dependencies=[_indicator_dep()],
        manifest_hash="m" * 64,
    )
    assert _round_trip(manifest, CatalogManifest) == manifest


@pytest.mark.unit
def test_serving_rows_round_trip() -> None:
    feature = ServingFeatureRow(
        feature_id=FeatureId(uuid4()),
        project_id=ProjectId(uuid4()),
        type_slug="grid_cell",
        geometry_wkb_hex="0103000000",
    )
    result = ServingIndicatorResultRow(
        feature_id=FeatureId(uuid4()),
        indicator_slug="population_per_sqkm",
        result_set_id=IndicatorResultSetId(uuid4()),
        value_numeric=1.0,
        computed_at=_NOW,
    )
    compare = ServingComparisonRow(
        feature_id=FeatureId(uuid4()),
        indicator_slug="population_per_sqkm",
        baseline_value_numeric=1.0,
        scenario_value_numeric=1.5,
        delta_numeric=0.5,
        scenario_id=ScenarioId(uuid4()),
    )
    assert _round_trip(feature, ServingFeatureRow) == feature
    assert _round_trip(result, ServingIndicatorResultRow) == result
    assert _round_trip(compare, ServingComparisonRow) == compare


@pytest.mark.unit
def test_scenario_chain_depth_constant_is_five() -> None:
    """Per 06_CANONICAL_DATA_MODEL.md catalog.scenario."""
    assert SCENARIO_CHAIN_MAX_DEPTH == 5


@pytest.mark.unit
def test_indicator_run_status_is_closed_enum() -> None:
    payload = _result_set().model_dump(mode="json")
    payload["status"] = "ghosted"
    with pytest.raises(ValidationError, match="status"):
        IndicatorResultSetRow.model_validate(payload)


@pytest.mark.unit
def test_output_kind_is_closed_enum() -> None:
    payload = _report_def().model_dump(mode="json")
    payload["output_kind"] = "epub"
    with pytest.raises(ValidationError, match="output_kind"):
        ReportDefinitionRow.model_validate(payload)


@pytest.mark.unit
def test_delta_kind_is_closed_enum() -> None:
    payload = _scenario_delta().model_dump(mode="json")
    payload["delta_kind"] = "feature_renew"
    with pytest.raises(ValidationError, match="delta_kind"):
        ScenarioDelta.model_validate(payload)
