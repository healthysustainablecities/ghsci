"""Backend-shared row→domain mappers for the DuckDB / Postgres adapter pair.

One mapper per entity, in one place, parameterized by the only two things the
engines actually disagree on:

- ``json_of(value, default)`` — DuckDB hands a JSON column back as raw text
  (or pre-parsed, column-type dependent) and NULL as ``None``; psycopg hands
  JSONB back already decoded. Each adapter passes its decoder; ``default``
  replaces a NULL column and mirrors the interface dataclass defaults.
- ``aware(dt)`` — DuckDB ``TIMESTAMP`` is naive and gets UTC attached on the
  way out; psycopg ``TIMESTAMPTZ`` is already aware, so Postgres passes
  identity. Applied to exactly the fields the adapters historically
  normalized — not blanket, so read semantics stay byte-for-byte.

Everything else in these functions was duplicated verbatim across the two
adapters (21 mapper pairs), which is how the backends drifted a NULL-column
default apart three separate times (``feature_type.metadata_json``,
``ingestion_run.parameters_json``/``details_json``: DuckDB leaked ``None``
through fields the interface declares as ``dict``). The shared mappers pin
the interface defaults; the contract tier holds both backends to them.

Engine-free on purpose: no duckdb or psycopg import may appear here — the
hooks are the entire per-engine surface.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from typing import Any

from ghsci.storage.errors import CycleDetectedError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    FileAssetId,
    IndicatorResultSetId,
    IngestionRunId,
    ObservationId,
    ProjectId,
    QuarantineRowId,
    RelationshipId,
    ReportRunId,
    RunId,
    ScenarioDeltaId,
    ScenarioId,
    TaskId,
    TaskRunId,
)
from ghsci.storage.interfaces.feature import FeatureRow
from ghsci.storage.interfaces.feature_relationship import RelationshipRow
from ghsci.storage.interfaces.feature_type import FeatureTypeRow
from ghsci.storage.interfaces.file_asset import FileAssetRow
from ghsci.storage.interfaces.incident import IncidentRecord
from ghsci.storage.interfaces.indicator_catalog import (
    IndicatorDefinitionRow,
    IndicatorDependencyRow,
    IndicatorInputRow,
)
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultRow,
    IndicatorResultSetRow,
)
from ghsci.storage.interfaces.ingestion_quarantine import QuarantineRow
from ghsci.storage.interfaces.ingestion_run import IngestionRunRow
from ghsci.storage.interfaces.observation import ObservationRow
from ghsci.storage.interfaces.phase_output_marker import PhaseOutputMarker
from ghsci.storage.interfaces.report import ReportDefinitionRow, ReportRunRow
from ghsci.storage.interfaces.run import RunRow
from ghsci.storage.interfaces.scenario import Scenario, ScenarioDelta
from ghsci.storage.interfaces.source_catalog import DataSourceRow
from ghsci.storage.interfaces.task import TaskRow


def detect_dependency_cycle(deps: list[IndicatorDependencyRow]) -> None:
    """Reject an indicator manifest whose dependency graph has a cycle.

    Backend-neutral validation both catalog repositories run before sync;
    lived in the DuckDB adapter and was imported across adapters from the
    Postgres one, which is the wrong direction for either to depend on.
    """
    graph: dict[str, list[str]] = defaultdict(list)
    for dep in deps:
        graph[dep.indicator_slug].append(dep.depends_on_slug)

    white, gray, black = 0, 1, 2
    color: dict[str, int] = defaultdict(int)

    def visit(node: str) -> None:
        color[node] = gray
        for nxt in graph.get(node, []):
            if color[nxt] == gray:
                raise CycleDetectedError(
                    "indicator dependency graph has a cycle",
                    context={"slug": node, "depends_on": nxt},
                )
            if color[nxt] == white:
                visit(nxt)
        color[node] = black

    for node in list(graph.keys()):
        if color[node] == white:
            visit(node)


#: Decode one JSON column: ``(raw value, default for NULL) -> Python value``.
JsonOf = Callable[[Any, Any], Any]
#: Normalize one datetime column (attach UTC on DuckDB, identity on Postgres).
Aware = Callable[[Any], Any]

Row = Mapping[str, Any]


def run_row(d: Row, *, json_of: JsonOf) -> RunRow:
    return RunRow(
        id=RunId(d["id"]),
        project_id=ProjectId(d["project_id"]),
        config_snapshot_id=ConfigSnapshotId(d["config_snapshot_id"]),
        kind=d["kind"],
        intent_json=json_of(d["intent_json"], {}),
        scenario_id=(
            ScenarioId(d["scenario_id"]) if d["scenario_id"] is not None else None
        ),
        status=d["status"],
        started_at=d["started_at"],
        completed_at=d["completed_at"],
        error=d["error"],
        created_by=d["created_by"],
        code_version=d["code_version"],
        trace_context=d["trace_context"],
        created_at=d["created_at"],
    )


def task_row(d: Row, *, json_of: JsonOf) -> TaskRow:
    return TaskRow(
        id=TaskId(d["id"]),
        run_id=RunId(d["run_id"]),
        kind=d["kind"],
        node_ref=d["node_ref"],
        depends_on_task_ids=[
            TaskId(dep) for dep in json_of(d["depends_on_task_ids"], [])
        ],
        status=d["status"],
        ingestion_run_id=(
            IngestionRunId(d["ingestion_run_id"])
            if d["ingestion_run_id"] is not None
            else None
        ),
        indicator_result_set_id=(
            IndicatorResultSetId(d["indicator_result_set_id"])
            if d["indicator_result_set_id"] is not None
            else None
        ),
        report_run_id=(
            ReportRunId(d["report_run_id"]) if d["report_run_id"] is not None else None
        ),
        started_at=d["started_at"],
        completed_at=d["completed_at"],
        error=d["error"],
        attempt=d["attempt"],
        created_at=d["created_at"],
    )


def file_asset_row(d: Row, *, json_of: JsonOf) -> FileAssetRow:
    return FileAssetRow(
        id=FileAssetId(d["id"]),
        source_id=DataSourceId(d["source_id"]) if d["source_id"] is not None else None,
        ingestion_run_id=(
            IngestionRunId(d["ingestion_run_id"])
            if d["ingestion_run_id"] is not None
            else None
        ),
        zone=d["zone"],
        storage_uri=d["storage_uri"],
        format=d["format"],
        crs=d["crs"],
        resolution=d["resolution"],
        bounds_json=json_of(d["bounds_json"], None),
        sha256=d["sha256"],
        size_bytes=d["size_bytes"],
        metadata_json=json_of(d["metadata_json"], None),
        created_at=d["created_at"],
    )


def data_source_row(d: Row, *, json_of: JsonOf) -> DataSourceRow:
    return DataSourceRow(
        id=DataSourceId(d["id"]),
        slot_name=d["slot_name"],
        provider=d["provider"],
        storage_type=d["storage_type"],
        integration_role=d["integration_role"],
        loader=d["loader"],
        preset_id=d["preset_id"],
        title=d["title"],
        short_name=d["short_name"],
        citations_json=list(json_of(d["citations_json"], [])),
        attribution=d["attribution"],
        license=d["license"],
        methodology_url=d["methodology_url"],
        coverage_temporal_from=d["coverage_temporal_from"],
        coverage_temporal_to=d["coverage_temporal_to"],
        coverage_spatial=d["coverage_spatial"],
        upstream_version=d["upstream_version"],
        last_known_upstream_version=d["last_known_upstream_version"],
        retrieved_at=d["retrieved_at"],
        source_url=d["source_url"],
        storage_uri=d["storage_uri"],
        expected_update_frequency=d["expected_update_frequency"],
        notes_json=dict(json_of(d["notes_json"], {})),
        created_at=d["created_at"],
    )


def quarantine_row(d: Row, *, json_of: JsonOf) -> QuarantineRow:
    return QuarantineRow(
        id=QuarantineRowId(d["id"]),
        ingestion_run_id=IngestionRunId(d["ingestion_run_id"]),
        record_kind=d["record_kind"],
        target_feature_type_slug=d["target_feature_type_slug"],
        target_attribute_key=d["target_attribute_key"],
        payload_json=json_of(d["payload_json"], None),
        error_code=d["error_code"],
        error_detail=d["error_detail"],
        expectation_id=d["expectation_id"],
        created_at=d["created_at"],
    )


def ingestion_run_row(d: Row, *, json_of: JsonOf) -> IngestionRunRow:
    return IngestionRunRow(
        id=IngestionRunId(d["id"]),
        source_id=DataSourceId(d["source_id"]),
        orchestrator=d["orchestrator"],
        phase_run_id=RunId(d["phase_run_id"]),
        transformation_step=d["transformation_step"],
        code_version=d["code_version"],
        idempotency_key=d["idempotency_key"],
        source_content_sha256=d["source_content_sha256"],
        status=d["status"],
        started_at=d["started_at"],
        completed_at=d["completed_at"],
        # The interface declares both as dict (default {}); DuckDB used to
        # leak None through a NULL column here. Pinned to the declared type.
        parameters_json=json_of(d["parameters_json"], {}),
        details_json=json_of(d["details_json"], {}),
        error=d["error"],
        config_snapshot_id=ConfigSnapshotId(d["config_snapshot_id"]),
    )


def feature_type_row(d: Row, *, json_of: JsonOf) -> FeatureTypeRow:
    return FeatureTypeRow(
        id=FeatureTypeId(d["id"]),
        type_slug=d["type_slug"],
        name=d["name"],
        geometry_family=d["geometry_family"],
        description=d["description"],
        parent_type_slug=d["parent_type_slug"],
        # dict per the interface (DuckDB used to leak None; see module doc).
        metadata_json=json_of(d["metadata_json"], {}),
    )


def incident_record(d: Row, *, json_of: JsonOf, aware: Aware) -> IncidentRecord:
    return IncidentRecord(
        id=str(d["id"]),
        project_id=str(d["project_id"]),
        run_id=str(d["run_id"]) if d["run_id"] is not None else None,
        task_id=str(d["task_id"]) if d["task_id"] is not None else None,
        occurred_at=aware(d["occurred_at"]),
        severity=d["severity"],
        error_code=d["error_code"],
        error_subtype=d["error_subtype"],
        component=d["component"],
        operation=d["operation"],
        user_message=d["user_message"],
        technical_summary=d["technical_summary"],
        retryable=bool(d["retryable"]),
        database_invalidated=bool(d["database_invalidated"]),
        code_version=d["code_version"],
        runtime_versions=json_of(d["runtime_versions_json"], {}),
        diagnostic_context=json_of(d["diagnostic_context_json"], {}),
        log_artifact_uri=d["log_artifact_uri"],
        created_at=aware(d["created_at"]),
    )


def observation_row(d: Row, *, json_of: JsonOf, aware: Aware) -> ObservationRow:
    return ObservationRow(
        id=ObservationId(d["id"]),
        feature_id=FeatureId(d["feature_id"]),
        source_id=DataSourceId(d["source_id"]),
        ingestion_run_id=IngestionRunId(d["ingestion_run_id"]),
        attribute_key=d["attribute_key"],
        value_type=d["value_type"],
        value_numeric=d["value_numeric"],
        value_text=d["value_text"],
        value_json=json_of(d["value_json"], None),
        unit=d["unit"],
        quality_flag=d["quality_flag"],
        confidence=d["confidence"],
        lineage_json=json_of(d["lineage_json"], {}),
        valid_from=aware(d["valid_from"]),
        valid_to=aware(d["valid_to"]),
        is_current=d["is_current"],
        created_at=aware(d["created_at"]),
    )


def feature_row(d: Row, *, json_of: JsonOf, aware: Aware) -> FeatureRow:
    return FeatureRow(
        id=FeatureId(d["id"]),
        feature_type_id=FeatureTypeId(d["feature_type_id"]),
        type_slug=d["type_slug"],
        source_id=DataSourceId(d["source_id"]),
        ingestion_run_id=IngestionRunId(d["ingestion_run_id"]),
        geometry_wkb_hex=d["geometry_hex"],
        name=d["name"],
        source_record_ref=d["source_record_ref"],
        attributes_json=json_of(d["attributes_json"], {}),
        valid_from=aware(d["valid_from"]),
        valid_to=aware(d["valid_to"]),
        is_current=d["is_current"],
        created_at=aware(d["created_at"]),
    )


def relationship_row(d: Row, *, json_of: JsonOf, aware: Aware) -> RelationshipRow:
    return RelationshipRow(
        id=RelationshipId(d["id"]),
        parent_feature_id=FeatureId(d["parent_feature_id"]),
        child_feature_id=FeatureId(d["child_feature_id"]),
        relationship_kind=d["relationship_kind"],
        relationship_metric=d["relationship_metric"],
        distance_m=d["distance_m"],
        derived_from_ingestion_run_id=IngestionRunId(
            d["derived_from_ingestion_run_id"]
        ),
        scenario_id=(
            ScenarioId(d["scenario_id"]) if d["scenario_id"] is not None else None
        ),
        is_removal=d["is_removal"],
        metadata_json=json_of(d["metadata_json"], {}),
        valid_from=aware(d["valid_from"]),
        valid_to=aware(d["valid_to"]),
        is_current=d["is_current"],
        created_at=aware(d["created_at"]),
    )


def indicator_definition_row(
    d: Row, *, json_of: JsonOf, aware: Aware
) -> IndicatorDefinitionRow:
    return IndicatorDefinitionRow(
        slug=d["slug"],
        name=d["name"],
        description=d["description"],
        category=d["category"],
        version=d["version"],
        status=d["status"],
        computation_kind=d["computation_kind"],
        implementation_ref=d["implementation_ref"],
        result_grain=d["result_grain"],
        applies_to=json_of(d["applies_to"], []),
        value_type=d["value_type"],
        unit=d["unit"],
        valid_min=d["valid_min"],
        valid_max=d["valid_max"],
        aggregation_method=d["aggregation_method"],
        parameters_json=json_of(d["parameters_json"], {}),
        materializations_json=json_of(d["materializations_json"], {}),
        metadata_json=json_of(d["metadata_json"], {}),
        synced_at=aware(d["synced_at"]),
    )


def indicator_input_row(d: Row, *, json_of: JsonOf) -> IndicatorInputRow:
    return IndicatorInputRow(
        indicator_slug=d["indicator_slug"],
        input_alias=d["input_alias"],
        input_kind=d["input_kind"],
        required=d["required"],
        feature_type_slug=d["feature_type_slug"],
        observation_attribute_key=d["observation_attribute_key"],
        feature_attribute_key=d["feature_attribute_key"],
        dependency_indicator_slug=d["dependency_indicator_slug"],
        asset_role=d["asset_role"],
        cardinality=d["cardinality"],
        filters_json=json_of(d["filters_json"], {}),
        metadata_json=json_of(d["metadata_json"], {}),
    )


def indicator_dependency_row(d: Row, *, json_of: JsonOf) -> IndicatorDependencyRow:
    return IndicatorDependencyRow(
        indicator_slug=d["indicator_slug"],
        depends_on_slug=d["depends_on_slug"],
        dependency_role=d["dependency_role"],
        weight=d["weight"],
        metadata_json=json_of(d["metadata_json"], {}),
    )


def indicator_result_set_row(
    d: Row, *, json_of: JsonOf, aware: Aware
) -> IndicatorResultSetRow:
    return IndicatorResultSetRow(
        id=IndicatorResultSetId(d["id"]),
        indicator_slug=d["indicator_slug"],
        task_run_id=TaskRunId(d["task_run_id"]),
        scenario_id=(
            ScenarioId(d["scenario_id"]) if d["scenario_id"] is not None else None
        ),
        source_ingestion_run_id=(
            IngestionRunId(d["source_ingestion_run_id"])
            if d["source_ingestion_run_id"] is not None
            else None
        ),
        config_snapshot_id=ConfigSnapshotId(d["config_snapshot_id"]),
        parameters_hash=d["parameters_hash"],
        parameters_json=json_of(d["parameters_json"], {}),
        input_fingerprint=d["input_fingerprint"],
        code_version=d["code_version"],
        status=d["status"],
        lineage_json=json_of(d["lineage_json"], {}),
        created_at=aware(d["created_at"]),
        completed_at=aware(d["completed_at"]),
        network_mode=d["network_mode"],
    )


def indicator_result_row(
    d: Row, *, json_of: JsonOf, aware: Aware
) -> IndicatorResultRow:
    return IndicatorResultRow(
        result_set_id=IndicatorResultSetId(d["result_set_id"]),
        feature_id=FeatureId(d["feature_id"]),
        value_type=d["value_type"],
        value_numeric=d["value_numeric"],
        value_text=d["value_text"],
        value_json=json_of(d["value_json"], None),
        unit=d["unit"],
        quality_flag=d["quality_flag"],
        confidence=d["confidence"],
        status=d["status"],
        lineage_json=json_of(d["lineage_json"], {}),
        computed_at=aware(d["computed_at"]),
    )


def report_definition_row(
    d: Row, *, json_of: JsonOf, aware: Aware
) -> ReportDefinitionRow:
    return ReportDefinitionRow(
        slug=d["slug"],
        name=d["name"],
        category=d["category"],
        output_kind=d["output_kind"],
        languages_supported=json_of(d["languages_supported"], []),
        inputs_json=json_of(d["inputs_json"], {}),
        parameters_json=json_of(d["parameters_json"], {}),
        metadata_json=json_of(d["metadata_json"], {}),
        synced_at=aware(d["synced_at"]),
    )


def report_run_row(d: Row, *, json_of: JsonOf, aware: Aware) -> ReportRunRow:
    return ReportRunRow(
        id=ReportRunId(d["id"]),
        report_slug=d["report_slug"],
        task_run_id=TaskRunId(d["task_run_id"]),
        config_snapshot_id=ConfigSnapshotId(d["config_snapshot_id"]),
        language=d["language"],
        parameters_json=json_of(d["parameters_json"], {}),
        sources_json=json_of(d["sources_json"], {}),
        indicator_result_set_ids=[
            IndicatorResultSetId(i) for i in json_of(d["indicator_result_set_ids"], [])
        ],
        output_asset_id=(
            FileAssetId(d["output_asset_id"])
            if d["output_asset_id"] is not None
            else None
        ),
        status=d["status"],
        error=d["error"],
        started_at=aware(d["started_at"]),
        completed_at=aware(d["completed_at"]),
    )


def scenario_row(d: Row, *, aware: Aware) -> Scenario:
    return Scenario(
        id=ScenarioId(d["id"]),
        project_id=ProjectId(d["project_id"]),
        name=d["name"],
        description=d["description"],
        parent_scenario_id=(
            ScenarioId(d["parent_scenario_id"])
            if d["parent_scenario_id"] is not None
            else None
        ),
        config_snapshot_id=ConfigSnapshotId(d["config_snapshot_id"]),
        created_by=d["created_by"],
        created_at=aware(d["created_at"]),
    )


def scenario_delta_row(d: Row, *, json_of: JsonOf, aware: Aware) -> ScenarioDelta:
    return ScenarioDelta(
        id=ScenarioDeltaId(d["id"]),
        scenario_id=ScenarioId(d["scenario_id"]),
        delta_kind=d["delta_kind"],
        target_feature_type_slug=d["target_feature_type_slug"],
        target_feature_id=(
            FeatureId(d["target_feature_id"])
            if d["target_feature_id"] is not None
            else None
        ),
        target_attribute_key=d["target_attribute_key"],
        payload_json=json_of(d["payload_json"], {}),
        derived_from_ingestion_run_id=(
            IngestionRunId(d["derived_from_ingestion_run_id"])
            if d["derived_from_ingestion_run_id"] is not None
            else None
        ),
        created_at=aware(d["created_at"]),
    )


def phase_output_marker_row(
    d: Row, *, json_of: JsonOf, aware: Aware
) -> PhaseOutputMarker:
    return PhaseOutputMarker(
        phase_output_id=str(d["phase_output_id"]),
        workflow_run_id=str(d["workflow_run_id"]),
        phase_run_id=str(d["phase_run_id"]),
        phase_key=d["phase_key"],
        input_fingerprint=d["input_fingerprint"],
        # Truthy on purpose (both adapters always did): "" and None both mean
        # "no scenario".
        scenario_id=str(d["scenario_id"]) if d["scenario_id"] else None,
        scenario_key=d["scenario_key"],
        generation=int(d["generation"]) if d["generation"] is not None else None,
        semantic_fingerprint=d["semantic_fingerprint"],
        upstream_output_ids_json=list(json_of(d["upstream_output_ids_json"], [])),
        artifact_manifest_json=json_of(d["artifact_manifest_json"], {}),
        validation_result_json=json_of(d["validation_result_json"], None),
        invalidates_json=list(json_of(d["invalidates_json"], [])),
        committed_at=aware(d["committed_at"]),
    )


__all__ = [
    "Aware",
    "JsonOf",
    "Row",
    "data_source_row",
    "detect_dependency_cycle",
    "feature_row",
    "feature_type_row",
    "file_asset_row",
    "incident_record",
    "indicator_definition_row",
    "indicator_dependency_row",
    "indicator_input_row",
    "indicator_result_row",
    "indicator_result_set_row",
    "ingestion_run_row",
    "observation_row",
    "phase_output_marker_row",
    "quarantine_row",
    "relationship_row",
    "report_definition_row",
    "report_run_row",
    "run_row",
    "scenario_delta_row",
    "scenario_row",
    "task_row",
]
