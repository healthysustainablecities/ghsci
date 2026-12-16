"""The digest of a result set's values, which its consumers are keyed on.

Early cutoff is only as safe as this digest: two outputs that a consumer could
tell apart must digest differently, and two runs that stored the same rows must
digest the same, whichever run it was and whichever shape the kernel returned.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from ghsci.indicators._result_writer import batch_rows
from ghsci.indicators._values_digest import (
    VALUES_DIGEST_KEY,
    result_values_digest,
    upstream_identity,
)
from ghsci.indicators.idl import IndicatorResultBatch, IndicatorResultRow

pytestmark = pytest.mark.unit

_IDS = [UUID(int=n) for n in (7, 3, 11, 5)]


class _Spec:
    slug = "digest-test"
    value_type = "numeric"
    unit = "people/km2"
    valid_min: float | None = 0.0
    valid_max: float | None = 100.0


def _rows(**override: Any) -> list[IndicatorResultRow]:
    rows = [
        IndicatorResultRow(
            feature_id=feature_id,
            value=value,
            confidence=0.5,
            lineage_json={"method": "m"},
        )
        for feature_id, value in zip(_IDS, (1.5, 2.0, 3.25, 4.0), strict=True)
    ]
    if override:
        rows[0] = rows[0].model_copy(update=override)
    return rows


def _digest(output: Any, spec: Any = None) -> str:
    return result_values_digest(spec or _Spec(), output)


def test_the_order_rows_arrive_in_does_not_matter() -> None:
    rows = _rows()
    assert _digest(rows) == _digest(list(reversed(rows)))


def test_a_batch_and_the_rows_it_stands_for_digest_the_same() -> None:
    batch = IndicatorResultBatch(
        feature_ids=_IDS,
        values=[1.5, 2.0, 3.25, 4.0],
        confidence=0.5,
        lineage_json={"method": "m"},
    )
    assert _digest(batch) == _digest(batch_rows(batch)) == _digest(_rows())


def test_a_batch_with_nulls_digests_as_the_rows_the_writer_stores() -> None:
    batch = IndicatorResultBatch(
        feature_ids=_IDS,
        values=[1.5, float("inf"), 3.25, 0.0],
        confidence=0.5,
        lineage_json={"method": "m"},
        nulls=[False, True, False, True],
        null_lineage_json={"reason": "beyond_max_distance"},
    )
    # The value under a null is not a value: it does not enter the digest.
    other_filler = IndicatorResultBatch(
        feature_ids=_IDS,
        values=[1.5, 0.0, 3.25, -9.0],
        confidence=0.5,
        lineage_json={"method": "m"},
        nulls=[False, True, False, True],
        null_lineage_json={"reason": "beyond_max_distance"},
    )
    assert _digest(batch) == _digest(batch_rows(batch)) == _digest(other_filler)


@pytest.mark.parametrize(
    "override",
    [
        {"value": 1.25},
        {"feature_id": uuid4()},
        {"confidence": 0.75},
        {"confidence": None},
        {"quality_flag": "low_coverage"},
        {"lineage_json": {"method": "other"}},
        {"value": None, "quality_flag": "null"},
    ],
)
def test_everything_a_consumer_can_read_moves_the_digest(
    override: dict[str, Any],
) -> None:
    assert _digest(_rows(**override)) != _digest(_rows())


def test_the_declared_unit_type_and_range_move_the_digest() -> None:
    base = _digest(_rows())

    class _OtherUnit(_Spec):
        unit = "people/ha"

    class _Integer(_Spec):
        value_type = "integer"

    class _NarrowRange(_Spec):
        # 4.0 is now stored with quality_flag 'suspect'.
        valid_max = 3.5

    whole = [IndicatorResultRow(feature_id=_IDS[0], value=2.0)]
    assert _digest(_rows(), _OtherUnit()) != base
    assert _digest(whole, _Integer()) != _digest(whole)
    assert _digest(_rows(), _NarrowRange()) != base


def test_a_missing_row_moves_the_digest() -> None:
    assert _digest(_rows()[1:]) != _digest(_rows())


def test_text_and_object_values_are_digested() -> None:
    class _Text(_Spec):
        value_type = "categorical"
        unit = None
        valid_min = valid_max = None

    class _Object(_Text):
        value_type = "object"

    def rows(value: Any) -> list[IndicatorResultRow]:
        return [IndicatorResultRow(feature_id=_IDS[0], value=value)]

    assert _digest(rows("a"), _Text()) != _digest(rows("b"), _Text())
    assert _digest(rows({"a": 1, "b": 2}), _Object()) == _digest(
        rows({"b": 2, "a": 1}), _Object()
    )
    assert _digest(rows({"a": 1}), _Object()) != _digest(rows({"a": 2}), _Object())


class _ResultSet:
    def __init__(self, lineage: dict[str, Any] | None) -> None:
        self.id = UUID(int=1)
        self.input_fingerprint = "fp-1"
        self.lineage_json = lineage
        self.grid_layer_digest: str | None = None


def test_a_consumer_is_keyed_on_the_values_its_upstream_recorded() -> None:
    first = _ResultSet({VALUES_DIGEST_KEY: "d1", "software": {"numpy": "1"}})
    recomputed = _ResultSet({VALUES_DIGEST_KEY: "d1", "software": {"numpy": "2"}})
    recomputed.id = UUID(int=2)
    recomputed.input_fingerprint = "fp-2"
    assert upstream_identity(first) == upstream_identity(recomputed)
    assert upstream_identity(_ResultSet({VALUES_DIGEST_KEY: "d2"})) != (
        upstream_identity(first)
    )


def test_a_consumer_of_a_grid_result_is_keyed_on_its_layer() -> None:
    first, recomputed = _ResultSet({}), _ResultSet({})
    recomputed.id, recomputed.input_fingerprint = UUID(int=2), "fp-2"
    first.grid_layer_digest = recomputed.grid_layer_digest = "d1"
    assert upstream_identity(first) == upstream_identity(recomputed) == "layer:d1"


def test_an_upstream_without_a_digest_keeps_its_id_and_fingerprint() -> None:
    """A set computed before the digest existed: keyed as before, so it can
    never stand in for a recompute whose values nobody digested."""
    for lineage in (None, {}, {VALUES_DIGEST_KEY: ""}):
        assert upstream_identity(_ResultSet(lineage)) == (
            "00000000-0000-0000-0000-000000000001|fp-1"
        )

    class _Bare:
        id = "rs-1"
        input_fingerprint = "fp-1"

    assert upstream_identity(_Bare()) == "rs-1|fp-1"
