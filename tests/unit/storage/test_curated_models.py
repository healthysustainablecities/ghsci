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
    IngestionRunId,
    ObservationId,
)
from ghsci.storage.interfaces import (
    ObservationRow,
    ObservationWrite,
)


def _round_trip(model: BaseModel, cls: type[BaseModel]) -> BaseModel:
    return cls.model_validate_json(model.model_dump_json())


_NOW = datetime.now(UTC)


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


@pytest.mark.unit
def test_observation_round_trip() -> None:
    row = _observation_row()
    assert _round_trip(row, ObservationRow) == row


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
