"""ADR 0021 decision 6: a value within 1e-9 of a declared bound is stored on it."""

from __future__ import annotations

from uuid import uuid4

import numpy as np

from ghsci.indicators._result_writer import (
    bounds_gate,
    bounds_gate_value,
    intermediate_values,
    snap_to_bounds,
    to_persisted_batch,
    to_persisted_rows,
)
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import FeatureInput, IndicatorResultBatch, IndicatorResultRow
from ghsci.storage.ids import FeatureId, IndicatorResultSetId

OVER = 100.00000000000004


def _spec(valid_min: float | None = 0.0, valid_max: float | None = 100.0):
    return IndicatorSpec(
        slug="test_pct",
        name="test",
        computation_kind="direct",
        implementation_ref="tests:test",
        result_grain="grid_cell",
        value_type="numeric",
        valid_min=valid_min,
        valid_max=valid_max,
        inputs={"features": FeatureInput(feature_type_slug="grid_cell")},
    )


def _row(value: float) -> IndicatorResultRow:
    return IndicatorResultRow(feature_id=FeatureId(uuid4()), value=value)


def test_snap_to_bounds_moves_only_values_within_tolerance() -> None:
    out = snap_to_bounds(np.array([OVER, 99.0, 100.1]), 0, 100)
    assert out.tolist() == [100.0, 99.0, 100.1]


def test_snap_to_bounds_handles_the_lower_bound_and_missing_bounds() -> None:
    assert snap_to_bounds(np.array([-4e-12, 0.5]), 0, 100).tolist() == [0.0, 0.5]
    values = np.array([OVER, -3e-12])
    assert snap_to_bounds(values, None, None) is values
    assert snap_to_bounds(np.array([OVER]), 0, None).tolist() == [OVER]


def test_snap_to_bounds_does_not_touch_values_inside() -> None:
    inside = np.array([0.0, 1e-12, 50.0, 99.99999999, 100.0])
    assert snap_to_bounds(inside, 0, 100).tolist() == inside.tolist()


def test_row_path_stores_a_hair_over_100_as_100_and_ok() -> None:
    rows = to_persisted_rows(_spec(), IndicatorResultSetId(uuid4()), [_row(OVER)])
    assert rows[0].value_numeric == 100.0
    assert rows[0].quality_flag == "ok"


def test_row_path_still_flags_a_real_violation() -> None:
    rows = to_persisted_rows(_spec(), IndicatorResultSetId(uuid4()), [_row(100.1)])
    assert rows[0].value_numeric == 100.1
    assert rows[0].quality_flag == "suspect"


def test_batch_path_snaps_and_flags() -> None:
    batch = IndicatorResultBatch(
        feature_ids=[FeatureId(uuid4()) for _ in range(3)],
        values=np.array([OVER, 99.0, 100.1]),
    )
    out = to_persisted_batch(_spec(), IndicatorResultSetId(uuid4()), batch)
    assert out.values.tolist() == [100.0, 99.0, 100.1]
    flags = np.broadcast_to(np.asarray(out.quality_flags), (3,)).tolist()
    assert flags == ["ok", "ok", "suspect"]


def test_intermediate_values_are_snapped() -> None:
    row = _row(OVER)
    assert intermediate_values(_spec(), [row]) == ({row.feature_id: 100.0}, {})


def test_digest_describes_the_snapped_stored_rows() -> None:
    """The digest keys caching on what is stored: an eps-over value digests the
    same as the same data exactly on the bound, as rows and as a batch."""
    from ghsci.indicators._values_digest import result_values_digest

    ids = [FeatureId(uuid4()) for _ in range(2)]
    spec = _spec()

    def rows(v: float) -> list[IndicatorResultRow]:
        return [
            IndicatorResultRow(feature_id=ids[0], value=v),
            IndicatorResultRow(feature_id=ids[1], value=50.0),
        ]

    def batch(v: float) -> IndicatorResultBatch:
        return IndicatorResultBatch(feature_ids=ids, values=np.array([v, 50.0]))

    assert result_values_digest(spec, rows(OVER)) == result_values_digest(
        spec, rows(100.0)
    )
    assert result_values_digest(spec, batch(OVER)) == result_values_digest(
        spec, batch(100.0)
    )
    assert result_values_digest(spec, batch(OVER)) == result_values_digest(
        spec, rows(100.0)
    )
    assert result_values_digest(spec, batch(100.1)) != result_values_digest(
        spec, batch(100.0)
    )


def test_bounds_gate_matches_snap_then_flag() -> None:
    spec = _spec()
    values = np.array([OVER, 99.0, 100.1, -0.5, 500.0, -4e-12])
    valued = np.array([True, True, True, True, False, True])
    snapped, out = bounds_gate(values, spec, valued)
    assert snapped.tolist() == [100.0, 99.0, 100.1, -0.5, 500.0, 0.0]
    assert out.tolist() == [False, False, True, True, False, False]
    for value, want_value, want_flag in zip(
        values.tolist(),
        snapped.tolist(),
        [False, False, True, True, True, False],
        strict=True,
    ):
        assert bounds_gate_value(value, spec) == (want_value, want_flag)
    assert bounds_gate_value(None, spec) == (None, False)
    assert bounds_gate_value(5.0, _spec(None, None)) == (5.0, False)
