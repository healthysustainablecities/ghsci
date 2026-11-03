"""Tier 2 — ``all_cities_walkability`` is legacy GHSCI's formula (parity step S5.1).

Legacy (global-indicators 08f9614e, ``ghsci.py:2795-2916``
``evaluate_relative_indicator``) computes, per grid cell,
``sum([(x - mean) / sd for x in (population density, intersection density,
daily living)])`` against the 25-city reference. The oracle below is that
expression, verbatim; the indicator must give the same doubles.
"""

from __future__ import annotations

import random
from types import SimpleNamespace
from typing import Any

import pytest

import ghsci.indicators.builtins.composites as composites
from ghsci.indicators.builtins.composites import all_cities_walkability
from ghsci.indicators.builtins.walkability_benchmark import load_bundled_benchmark

pytestmark = pytest.mark.unit

# legacy grid column -> ghsci input alias, in legacy's order
_LEGACY_ORDER = {
    "local_nh_population_density": "pop_density",
    "local_nh_intersection_density": "intersection_density",
    "local_daily_living": "daily_living",
}


def _benchmark() -> list[Any]:
    components, _ = load_bundled_benchmark()
    return [SimpleNamespace(value_type="object", value_json=components)]


def test_matches_legacy_formula_bitwise() -> None:
    rng = random.Random(516)
    cells = [f"cell_{i}" for i in range(500)]
    values = {
        "pop_density": {c: rng.uniform(0, 40000) for c in cells},
        "intersection_density": {c: rng.uniform(0, 300) for c in cells},
        "daily_living": {c: float(rng.randint(0, 3)) for c in cells},
    }
    batch = all_cities_walkability(None, {**values, "benchmark": _benchmark()}, None)

    components, _ = load_bundled_benchmark()
    reference = {  # legacy indicators.yml:186-189, keyed as legacy keys it
        "local_nh_population_density": components["pop_density"],
        "local_nh_intersection_density": components["intersection_density"],
        "local_daily_living": components["daily_living"],
    }
    expected = {
        c: sum(
            [
                (values[alias][c] - reference[x]["mean"]) / reference[x]["sd"]
                for x, alias in _LEGACY_ORDER.items()
            ]
        )
        for c in cells
    }
    got = dict(zip(batch.feature_ids, batch.values, strict=True))
    assert set(got) == set(cells)
    assert all(got[c].hex() == expected[c].hex() for c in cells)


def test_cell_missing_a_component_has_no_value() -> None:
    """Legacy's NaN propagates through the sum; ghsci emits no row instead."""
    values = {
        "pop_density": {"a": 5000.0, "b": 9000.0},
        "intersection_density": {"a": 80.0, "b": float("nan")},
        "daily_living": {"a": 2.0},
    }
    batch = all_cities_walkability(None, {**values, "benchmark": _benchmark()}, None)
    assert list(batch.feature_ids) == ["a"]


def test_each_published_term_is_legacys_z_column_and_they_sum_to_the_index() -> None:
    """Legacy keeps ``z_<column>`` beside ``all_cities_walkability`` (their sum)."""
    rng = random.Random(1102)
    cells = [f"cell_{i}" for i in range(200)]
    values = {
        alias: {c: rng.uniform(0, 300) for c in cells}
        for alias in _LEGACY_ORDER.values()
    }
    components, _ = load_bundled_benchmark()
    terms = {}
    for column, alias in _LEGACY_ORDER.items():
        batch = getattr(composites, f"z_{column}")(
            None, {alias: values[alias], "benchmark": _benchmark()}, None
        )
        got = dict(zip(batch.feature_ids, batch.values, strict=True))
        stats = components[alias]
        assert all(
            got[c].hex() == ((values[alias][c] - stats["mean"]) / stats["sd"]).hex()
            for c in cells
        )
        terms[column] = got
    index = all_cities_walkability(None, {**values, "benchmark": _benchmark()}, None)
    for cell, value in zip(index.feature_ids, index.values, strict=True):
        assert value.hex() == sum(terms[x][cell] for x in _LEGACY_ORDER).hex()
