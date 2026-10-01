from __future__ import annotations

from uuid import uuid4

import pytest

from ghsci.indicators._result_writer import auto_columnar_batch, to_persisted_rows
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


def test_a_value_outside_the_valid_range_is_flagged_not_rejected() -> None:
    """Out-of-range is data, not a broken kernel contract.

    This file's other cases are contract violations and raise. A value merely
    outside ``valid_min`` / ``valid_max`` is well-formed, so it persists with
    ``quality_flag='suspect'`` and the run continues — see the rationale on
    ``iter_persisted_rows`` and the fuller cases in
    ``test_indicator_result_bounds.py``.
    """
    spec = _spec(value_type="numeric", valid_min=0.0, valid_max=10.0)
    rows = to_persisted_rows(spec, IndicatorResultSetId(uuid4()), [_row(11.0)])
    assert [row.quality_flag for row in rows] == ["suspect"]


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


def test_large_uniform_numeric_rows_adapt_to_columnar_batch() -> None:
    rows = [_row(float(index)) for index in range(1_024)]
    batch = auto_columnar_batch(_spec(value_type="numeric"), rows)
    assert batch is not None
    assert len(batch.feature_ids) == len(batch.values) == 1_024


def test_heterogeneous_quality_stays_on_row_path() -> None:
    rows = [_row(float(index)) for index in range(1_024)]
    rows[-1] = _row(1.0, quality_flag="suspect")
    assert auto_columnar_batch(_spec(value_type="numeric"), rows) is None


def test_intermediate_values_match_the_storage_row_path(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A compute intermediate skips the storage rows, not their checks: same
    ``{feature_id: value}``, same null handling, same out-of-range warning."""
    import logging

    from ghsci.indicators._result_writer import intermediate_values

    spec = _spec(value_type="numeric", valid_min=0.0, valid_max=10.0)
    rows = [_row(3.5), _row(None, quality_flag="null"), _row(11), _row(-2.0)]

    with caplog.at_level(logging.WARNING):
        expected = {
            row.feature_id: row.value_numeric
            for row in to_persisted_rows(spec, IndicatorResultSetId(uuid4()), rows)
        }
        storage_warnings = [r.getMessage() for r in caplog.records]
        caplog.clear()
        actual = intermediate_values(spec, rows)
        lean_warnings = [r.getMessage() for r in caplog.records]

    assert actual == expected
    assert list(actual) == list(expected)
    assert all(type(value) is float for value in actual.values() if value is not None)
    assert lean_warnings == storage_warnings and len(lean_warnings) == 1


@pytest.mark.parametrize(
    ("value", "value_type", "message"),
    [
        (float("nan"), "numeric", "non-finite"),
        (1.25, "integer", "non-integral"),
        (True, "numeric", "boolean"),
    ],
)
def test_intermediate_values_keep_the_contract_checks(
    value: object, value_type: str, message: str
) -> None:
    from ghsci.indicators._result_writer import intermediate_values

    with pytest.raises(IndicatorWorkerError, match=message):
        intermediate_values(_spec(value_type=value_type), [_row(value)])
