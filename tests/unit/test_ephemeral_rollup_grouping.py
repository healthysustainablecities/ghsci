"""The mean of a result's values over their parents, grouped with arrays.

``grouped_mean_of_values`` must return what grouping them one by one returns: the
same parents, in the same order, each mean ``math.fsum`` over the count."""

from __future__ import annotations

import math
import random
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from ghsci.indicators._input_resolver import (
    InputResolver,
    _parent_index,
    grouped_mean_of_values,
)

pytestmark = pytest.mark.unit


def _one_by_one(
    values: dict[Any, float | None], relationships: list[Any]
) -> dict[Any, float]:
    parent_by_child: dict[Any, Any] = {
        r.child_feature_id: r.parent_feature_id for r in relationships
    }
    grouped: dict[Any, list[float]] = {}
    for child, value in values.items():
        if child in parent_by_child:
            usable = grouped.setdefault(parent_by_child[child], [])
            if value is not None and math.isfinite(value):
                usable.append(value)
    return {p: math.fsum(v) / len(v) for p, v in grouped.items() if v}


# The builtin ``sum`` gives another double in this order than reversed: a mean that
# is not a correctly rounded sum differs on them.
_ORDER_SENSITIVE = [7.0, 1e16, -1e16, 1 / 3, 1 / 3]


def _fixture(seed: int) -> tuple[dict[Any, float | None], list[Any]]:
    """Children in no particular order, some without an edge and some with
    two (the last wins); values null, NaN, infinite or finite; one parent whose
    children are all unusable, parents whose first child carries no value, and
    one parent whose children show the order they are summed in."""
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
def test_array_grouping_returns_what_grouping_one_by_one_returns(seed: int) -> None:
    values, relationships = _fixture(seed)
    parents, parent_of_child = _parent_index(relationships)

    expected = _one_by_one(values, relationships)
    actual = grouped_mean_of_values(values, parents, parent_of_child)

    assert list(actual.items()) == list(expected.items())  # order and doubles
    backwards = dict(reversed(values.items()))
    assert grouped_mean_of_values(backwards, parents, parent_of_child) == actual


def test_nothing_to_group() -> None:
    values, relationships = _fixture(4)
    parents, parent_of_child = _parent_index(relationships)

    assert grouped_mean_of_values({}, parents, parent_of_child) == {}
    assert grouped_mean_of_values(dict.fromkeys(values), parents, parent_of_child) == {}


def test_a_baseline_mean_reads_each_childs_parent_not_every_edge() -> None:
    """No ``list_relationship_lineage_by_kind`` here: asking for it would fail."""
    backend = SimpleNamespace(
        feature_relationship=SimpleNamespace(
            current_parent_by_child=lambda **_: {"a": "p", "b": "q", "c": "p"},
            digest_current_relationship_lineage=lambda **_: "edges",
        ),
        feature=SimpleNamespace(digest_current_features=lambda **_: "parents"),
    )
    resolver = InputResolver(backend, registry=SimpleNamespace())  # type: ignore[arg-type]
    resolved = resolver._mean(
        {"a": 1.0, "b": 5.0, "c": 2.0},
        upstream_rs=SimpleNamespace(
            id="rs", input_fingerprint="fp", lineage_json={}, grid_layer_digest="d"
        ),
        child_type_slug="sample_point",
        parent_type_slug="grid_cell",
        scenario_id=None,
        strategy="projection",  # type: ignore[arg-type]
    )
    assert resolved.data == {"p": 1.5, "q": 5.0}
