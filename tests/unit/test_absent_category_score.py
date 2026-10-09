"""Tier 2 — an access score for a category no sample point reaches (``absent_category_score``).

Legacy GHSCI's ``binary_access_score`` (and ``soft_access_score``) return a score column as NaN
when its distances are null for EVERY origin: a city with no convenience store within the walk
of any sample point has no convenience score at all, not a score of 0. Elsewhere an origin that
reaches nothing scores 0. ghsci's own rule scores every origin 0 either way. The golden file holds
what legacy's own functions returned for columns that each pin one rule; the composites that
read a missing score follow legacy's ``sum`` and ``max``, which skip NaN.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ghsci.indicators.builtins._params import AccessScoreParams, DailyLivingParams
from ghsci.indicators.builtins.access_scores import _score_kernel
from ghsci.indicators.builtins.composites import (
    sp_access_pt_any_score,
    sp_daily_living_score,
)
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.unit

GOLDEN = json.loads(
    (
        Path(__file__).parent.parent / "fixtures" / "access_score_legacy_golden.json"
    ).read_text()
)
CASES = {c["name"]: c for c in GOLDEN["cases"]}
LEGACY = SimpleNamespace(methodology=resolve_methodology("legacy_v4_16"))
OWN = SimpleNamespace(methodology=resolve_methodology("legacy_v0"))


def _score(
    ctx: Any, distances: list[float | None], **params: Any
) -> list[float | None]:
    ids = list(range(len(distances)))
    batch = _score_kernel(
        ctx,
        {"distance_m": dict(zip(ids, distances, strict=True))},
        AccessScoreParams(**params),
    )
    nulls = batch.nulls or [False] * len(ids)
    return [
        None if is_null else float(v)
        for v, is_null in zip(batch.values, nulls, strict=True)
    ]


def _values(batch: Any) -> dict[Any, float]:
    return dict(zip(batch.feature_ids, batch.values, strict=True))


# ---------------------------------------------------------------------------
# Legacy's own functions, replayed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(CASES))
@pytest.mark.parametrize("method", ["binary", "soft"])
def test_the_score_equals_what_legacys_function_returned(
    name: str, method: str
) -> None:
    case = CASES[name]
    got = _score(
        LEGACY,
        case["distances"],
        scoring="binary" if method == "binary" else "soft_threshold",
    )
    for g, e in zip(got, case[method], strict=True):
        assert (g is None and e is None) or (
            g is not None
            and e is not None
            and math.isclose(g, e, rel_tol=1e-12, abs_tol=0)
        ), (name, method)


def test_a_category_nobody_reaches_is_null_for_every_origin() -> None:
    got = _score(LEGACY, CASES["none_reached"]["distances"])
    assert got == [None] * 6
    batch = _score_kernel(
        LEGACY,
        {"distance_m": {i: None for i in range(3)}},
        AccessScoreParams(),
    )
    assert batch.null_lineage_json == {"reason": "category_unreachable_everywhere"}


def test_one_origin_that_reaches_it_makes_the_others_zero_not_null() -> None:
    assert _score(LEGACY, CASES["one_reached"]["distances"]) == [0.0, 0.0, 0.0, 1.0]


def test_every_other_methodology_scores_those_origins_zero() -> None:
    assert _score(OWN, CASES["none_reached"]["distances"]) == [0.0] * 6
    for version in ("legacy_v0", "v1", "legacy_v4_16"):
        assert resolve_methodology(version).absent_category_score == (
            "nan" if version == "legacy_v4_16" else "zero"
        )


def test_no_origins_at_all_is_no_scores() -> None:
    assert _score(LEGACY, []) == []


# ---------------------------------------------------------------------------
# The composites that read a missing score
# ---------------------------------------------------------------------------


def _daily(ctx: Any, **components: dict[int, float]) -> dict[Any, float]:
    inputs = {"fresh_food_market": {}, "convenience": {}, "pt_any": {}, **components}
    return _values(sp_daily_living_score(ctx, inputs, DailyLivingParams(formula="sum")))


def test_daily_living_adds_the_scores_that_exist() -> None:
    """pandas ``sum(axis=1)`` skips NaN: with no convenience score the other two still count."""
    food = {0: 1.0, 1: 0.0, 2: 1.0}
    pt = {0: 1.0, 1: 1.0, 2: 0.0}
    assert _daily(LEGACY, fresh_food_market=food, pt_any=pt) == {0: 2.0, 1: 1.0, 2: 1.0}


def test_daily_living_without_a_score_is_empty_under_the_other_methodologies() -> None:
    food = {0: 1.0}
    pt = {0: 1.0}
    assert _daily(OWN, fresh_food_market=food, pt_any=pt) == {}


def test_daily_living_with_all_three_scores_is_the_plain_sum() -> None:
    food, shop, pt = {0: 1.0, 1: 0.0}, {0: 1.0, 1: 0.0}, {0: 1.0, 1: 1.0}
    expected = {0: 3.0, 1: 1.0}
    assert (
        _daily(LEGACY, fresh_food_market=food, convenience=shop, pt_any=pt) == expected
    )
    assert _daily(OWN, fresh_food_market=food, convenience=shop, pt_any=pt) == expected


def test_the_transit_score_is_the_larger_of_the_scores_that_exist() -> None:
    """Legacy ``max(axis=1)`` skips NaN: NaN only where both are NaN."""
    osm = {0: 0.0, 1: 1.0}
    both = _values(
        sp_access_pt_any_score(LEGACY, {"osm": osm, "gtfs": {0: 1.0, 1: 0.0}}, None)
    )
    assert both == {0: 1.0, 1: 1.0}
    assert (
        _values(sp_access_pt_any_score(LEGACY, {"osm": osm, "gtfs": {}}, None)) == osm
    )
    assert (
        _values(sp_access_pt_any_score(LEGACY, {"osm": {}, "gtfs": osm}, None)) == osm
    )
    assert _values(sp_access_pt_any_score(LEGACY, {"osm": {}, "gtfs": {}}, None)) == {}
