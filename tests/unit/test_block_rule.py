"""Tier 2 — how an overview block shows its members: one rule for the bake and tiles."""

from __future__ import annotations

import pytest

import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
from ghsci.indicators import indicator_registry
from ghsci.storage.interfaces.feature import block_rule

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("unit", "method", "rule"),
    [
        ("count", "sum", "peak"),
        ("score_0_100", "weighted_mean", "weighted"),
        ("m", "mean", "mean"),
        ("people", "sum", "mean"),
        (None, None, "mean"),
    ],
)
def test_block_rule(unit: str | None, method: str | None, rule: str) -> None:
    assert block_rule(unit, method) == rule


def test_every_grid_count_of_the_catalog_shows_its_busiest_cell() -> None:
    counts = {
        spec.slug
        for spec in indicator_registry.all_specs()
        if spec.result_grain == "grid_cell"
        and block_rule(spec.unit, spec.aggregation_method) == "peak"
    }
    assert "grid_dest_count_food_court" in counts
    assert "grid_intersection_count" in counts
    assert "grid_population" not in counts
