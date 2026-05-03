"""Tier 2 — JSON round-trip + invariant checks for curated-side models."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from ghsci.catalog.enums import RELATIONSHIP_KINDS, VALUE_TYPES
from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ObservationId,
    RelationshipId,
)
from ghsci.storage.interfaces import (
    FeatureRow,
    FeatureTypeRow,
    FeatureWrite,
    ObservationRow,
    ObservationWrite,
    RelationshipRow,
    RelationshipWrite,
)


def _round_trip(model: BaseModel, cls: type[BaseModel]) -> BaseModel:
    return cls.model_validate_json(model.model_dump_json())


_NOW = datetime.now(UTC)


def _feature_type_row() -> FeatureTypeRow:
    return FeatureTypeRow(
        id=FeatureTypeId(uuid4()),
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
        parent_type_slug="region",
    )


def _feature_row() -> FeatureRow:
    return FeatureRow(
        id=FeatureId(uuid4()),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="grid_cell",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex="0103000000",
        source_record_ref="cell_42",
        valid_from=_NOW,
        is_current=True,
        created_at=_NOW,
    )


def _observation_row(**overrides: object) -> ObservationRow:
    base = dict(
        id=ObservationId(uuid4()),
        feature_id=FeatureId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        attribute_key="population_total",
        value_type="numeric",
        value_numeric=1234.5,
        unit="people",
        valid_from=_NOW,
        is_current=True,
        created_at=_NOW,
    )
    base.update(overrides)
    return ObservationRow(**base)  # type: ignore[arg-type]


def _relationship_row() -> RelationshipRow:
    return RelationshipRow(
        id=RelationshipId(uuid4()),
        parent_feature_id=FeatureId(uuid4()),
        child_feature_id=FeatureId(uuid4()),
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=IngestionRunId(uuid4()),
        valid_from=_NOW,
        is_current=True,
        created_at=_NOW,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "factory,cls",
    [
        (_feature_type_row, FeatureTypeRow),
        (_feature_row, FeatureRow),
        (_relationship_row, RelationshipRow),
    ],
)
def test_curated_row_json_round_trip(factory, cls) -> None:  # type: ignore[no-untyped-def]
    row = factory()
    assert _round_trip(row, cls) == row


@pytest.mark.unit
def test_observation_round_trip() -> None:
    row = _observation_row()
    assert _round_trip(row, ObservationRow) == row


@pytest.mark.unit
def test_observation_requires_exactly_one_value() -> None:
    """Per ``06_CANONICAL_DATA_MODEL.md`` 'Value-column-union invariant'."""
    with pytest.raises(ValidationError, match="exactly one"):
        _observation_row(value_text="explicit-second-value")


@pytest.mark.unit
def test_observation_null_quality_flag_allows_no_value() -> None:
    """quality_flag='null' is the canonical no-value encoding."""
    row = _observation_row(value_numeric=None, quality_flag="null")
    assert row.quality_flag == "null"


@pytest.mark.unit
def test_feature_write_round_trip() -> None:
    write = FeatureWrite(
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="grid_cell",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex="0103000000",
        source_record_ref="cell_42",
        valid_from=_NOW,
    )
    assert _round_trip(write, FeatureWrite) == write


@pytest.mark.unit
def test_observation_write_round_trip() -> None:
    write = ObservationWrite(
        feature_id=FeatureId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        attribute_key="population_total",
        value_type="numeric",
        value_numeric=1234.5,
        unit="people",
        valid_from=_NOW,
    )
    assert _round_trip(write, ObservationWrite) == write


@pytest.mark.unit
def test_relationship_write_round_trip() -> None:
    write = RelationshipWrite(
        parent_feature_id=FeatureId(uuid4()),
        child_feature_id=FeatureId(uuid4()),
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=IngestionRunId(uuid4()),
        valid_from=_NOW,
    )
    assert _round_trip(write, RelationshipWrite) == write


@pytest.mark.unit
def test_relationship_kinds_match_catalog_enum() -> None:
    """Drift between the type Literal and ghsci.catalog.enums fails here."""
    from ghsci.storage.interfaces.feature_relationship import RelationshipKind

    declared = set(RelationshipKind.__args__)  # type: ignore[attr-defined]
    catalog = set(RELATIONSHIP_KINDS)
    assert declared == catalog


@pytest.mark.unit
def test_value_types_match_catalog_enum() -> None:
    """Drift between observation ValueType Literal and catalog enum fails here."""
    from ghsci.storage.interfaces.observation import ValueType

    declared = set(ValueType.__args__)  # type: ignore[attr-defined]
    catalog = set(VALUE_TYPES)
    assert declared == catalog


@pytest.mark.unit
def test_feature_type_geometry_family_is_closed_enum() -> None:
    payload = _feature_type_row().model_dump(mode="json")
    payload["geometry_family"] = "blob"
    with pytest.raises(ValidationError, match="geometry_family"):
        FeatureTypeRow.model_validate(payload)


@pytest.mark.unit
def test_relationship_kind_is_closed_enum() -> None:
    payload = _relationship_row().model_dump(mode="json")
    payload["relationship_kind"] = "wormhole"
    with pytest.raises(ValidationError, match="relationship_kind"):
        RelationshipRow.model_validate(payload)
