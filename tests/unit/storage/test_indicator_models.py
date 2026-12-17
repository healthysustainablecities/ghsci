"""Tier 2 — JSON round-trip + invariants for indicator/scenario/serving."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ghsci.storage.ids import (
    FeatureId,
    IndicatorResultSetId,
)
from ghsci.storage.interfaces import (
    IndicatorResultRow,
)

_NOW = datetime.now(UTC)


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


@pytest.mark.unit
def test_indicator_result_round_trip() -> None:
    """The value-union validator must hand the row back, not only check it."""
    row = _result_row()
    assert IndicatorResultRow.model_validate_json(row.model_dump_json()) == row


@pytest.mark.unit
def test_indicator_result_value_invariant() -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        _result_row(value_text="cannot also be set")
