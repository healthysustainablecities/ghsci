"""An intermediate's grid rollup is grouped with arrays, not a row per child.

``grouped_mean_of_values`` must return exactly what the row grouping it
replaced returned: the same parents, in the same order, with the same doubles.
The builtin ``sum`` is not order-free, so "the same doubles" means each
parent's children summed in the intermediate's own order. The row grouping is
kept below, verbatim, as the oracle."""

from __future__ import annotations

import math
import random
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from ghsci.indicators._input_resolver import (
    _EphemeralResultRow,
    _parent_index,
    grouped_mean_of_values,
)
from ghsci.indicators.builtins._kernels import grouped_mean

pytestmark = pytest.mark.unit


def _row_grouping(
    values: dict[Any, float | None], relationships: list[Any]
) -> dict[Any, float]:
    """``_group_rows_by_parent`` + ``grouped_mean`` as the resolver ran them."""
    rows = [_EphemeralResultRow(fid, value) for fid, value in values.items()]
    parent_by_child: dict[Any, Any] = {
        r.child_feature_id: r.parent_feature_id for r in relationships
    }
    grouped: dict[Any, list[Any]] = {}
    for row in rows:
        parent_id = parent_by_child.get(row.feature_id)
        if parent_id is None:
            continue
        grouped.setdefault(parent_id, []).append(row)
    return {row.feature_id: row.value for row in grouped_mean(grouped)}


# The builtin ``sum`` compensates ordinary rounding (Neumaier), so random
# values almost never show their order. These do: summed in this order they
# give 7.666666666666666, reversed or sorted either way 7.666666666666667.
_ORDER_SENSITIVE = [7.0, 1e16, -1e16, 1 / 3, 1 / 3]


def _fixture(seed: int) -> tuple[dict[Any, float | None], list[Any]]:
    """Children in no particular order, some without an edge and some with
    two (the last wins); values null, NaN, infinite or finite; one parent whose
    children are all unusable, parents whose first child carries no value, and
    one parent whose children sum to a different double in any other order."""
    rng = random.Random(seed)
    parents = [UUID(int=rng.getrandbits(128)) for _ in range(150)]
    children = [UUID(int=rng.getrandbits(128)) for _ in range(4000)]
    relationships = [
        SimpleNamespace(child_feature_id=child, parent_feature_id=rng.choice(parents))
        for child in children[:3700]
    ]
    relationships += [
        SimpleNamespace(child_feature_id=child, parent_feature_id=rng.choice(parents))
        for child in rng.sample(children[:3700], 300)
    ]
    rng.shuffle(relationships)
    empty_parent = parents[0]
    relationships = [r for r in relationships if r.parent_feature_id != empty_parent]
    relationships += [
        SimpleNamespace(child_feature_id=c, parent_feature_id=empty_parent)
        for c in children[3700:3705]
    ]
    planted_parent, planted = parents[1], children[3705:3710]
    relationships = [r for r in relationships if r.parent_feature_id != planted_parent]
    relationships += [
        SimpleNamespace(child_feature_id=c, parent_feature_id=planted_parent)
        for c in planted
    ]

    def draw(child: UUID) -> float | None:
        if child in children[3700:3705]:
            return rng.choice([None, math.nan, math.inf])
        roll = rng.random()
        if roll < 0.05:
            return None
        if roll < 0.07:
            return rng.choice([math.nan, math.inf, -math.inf])
        return rng.uniform(-1, 1) * 10.0 ** rng.randint(-8, 12)

    order = [c for c in children if c not in planted]
    rng.shuffle(order)
    for position, child in zip((10, 900, 1800, 2700, 3600), planted, strict=True):
        order.insert(position, child)
    values = {child: draw(child) for child in order}
    values.update(zip(planted, _ORDER_SENSITIVE, strict=True))
    return values, relationships


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_array_grouping_returns_what_the_row_grouping_returned(seed: int) -> None:
    values, relationships = _fixture(seed)
    parents, parent_of_child = _parent_index(relationships)

    expected = _row_grouping(values, relationships)
    actual = grouped_mean_of_values(values, parents, parent_of_child)

    assert list(actual.items()) == list(expected.items())  # order and doubles


def test_the_fixture_is_sensitive_to_summation_order() -> None:
    """Otherwise a grouping that reorders children would pass the test above."""
    values, relationships = _fixture(1)
    parent_by_child = {r.child_feature_id: r.parent_feature_id for r in relationships}
    by_parent: dict[Any, list[float]] = {}
    for child, value in values.items():
        if child in parent_by_child and value is not None and math.isfinite(value):
            by_parent.setdefault(parent_by_child[child], []).append(value)
    assert any(
        sum(v) != sum(reversed(v)) and sum(v) != sum(sorted(v))
        for v in by_parent.values()
    )
    # A parent whose first child has no usable value is still placed by that
    # child, which changes the output order if the grouping filters too early.
    first_child: dict[Any, Any] = {}
    for child in values:
        if child in parent_by_child:
            first_child.setdefault(parent_by_child[child], child)
    assert any(
        values[child] is None or not math.isfinite(values[child])  # type: ignore[arg-type]
        for parent, child in first_child.items()
        if parent in by_parent
    )


def test_nothing_to_group() -> None:
    values, relationships = _fixture(4)
    parents, parent_of_child = _parent_index(relationships)

    assert grouped_mean_of_values({}, parents, parent_of_child) == {}
    assert grouped_mean_of_values(dict.fromkeys(values), parents, parent_of_child) == {}
