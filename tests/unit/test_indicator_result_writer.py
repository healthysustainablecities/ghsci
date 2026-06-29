from __future__ import annotations

from uuid import uuid4

import pytest

from ghsci.indicators._result_writer import to_persisted_rows
from ghsci.indicators._worker_errors import IndicatorWorkerError
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import FeatureInput, IndicatorResultRow
from ghsci.storage.ids import FeatureId, IndicatorResultSetId


def _spec(
    *,
    value_type: str = "numeric",
    valid_min: float | None = None,
    valid_max: float | None = None,
) -> IndicatorSpec:
    return IndicatorSpec(
        slug=f"test_{value_type}",
        name="test",
        computation_kind="direct",
        implementation_ref="tests:test",
        result_grain="grid_cell",
        value_type=value_type,
        valid_min=valid_min,
        valid_max=valid_max,
        inputs={"features": FeatureInput(feature_type_slug="grid_cell")},
    )


def _row(value: object, *, quality_flag: str = "ok") -> IndicatorResultRow:
    return IndicatorResultRow(
        feature_id=FeatureId(uuid4()),
        value=value,  # type: ignore[arg-type]
        quality_flag=quality_flag,  # type: ignore[arg-type]
    )


def _persist(value: object, spec: IndicatorSpec) -> None:
    to_persisted_rows(spec, IndicatorResultSetId(uuid4()), [_row(value)])


def test_integer_result_must_be_integral() -> None:
    with pytest.raises(IndicatorWorkerError, match="non-integral"):
        _persist(1.25, _spec(value_type="integer"))


def test_numeric_result_must_be_finite() -> None:
    with pytest.raises(IndicatorWorkerError, match="non-finite"):
        _persist(float("nan"), _spec(value_type="numeric"))


def test_numeric_result_must_respect_valid_range() -> None:
    with pytest.raises(IndicatorWorkerError, match="above valid_max"):
        _persist(11.0, _spec(value_type="numeric", valid_min=0.0, valid_max=10.0))


def test_null_quality_flag_rejects_non_null_value() -> None:
    with pytest.raises(IndicatorWorkerError, match="quality_flag='null'"):
        to_persisted_rows(
            _spec(value_type="numeric"),
            IndicatorResultSetId(uuid4()),
            [_row(1.0, quality_flag="null")],
        )


def test_declared_value_type_is_enforced() -> None:
    with pytest.raises(IndicatorWorkerError, match="non-string"):
        _persist(1.0, _spec(value_type="text"))
