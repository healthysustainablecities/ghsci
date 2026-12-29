"""The walk a published access share is labelled with, from its scores' parameters."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from ghsci.indicators.access_views import WalkRule, published_walk_rules


def _sets(**params: dict[str, Any]) -> Any:
    return {slug: SimpleNamespace(parameters_json=p) for slug, p in params.items()}


@pytest.mark.unit
def test_each_share_has_the_walk_of_its_own_scores() -> None:
    share = "pop_pct_access_500m_{}_score".format
    rules = published_walk_rules(
        _sets(
            pop_pct_access_500m_convenience_score={},
            pct_access_500m_convenience_score={"threshold_m": 800},
            # The better of two sources, each scored at its own distance.
            pop_pct_access_500m_pt_any_score={},
            sp_access_pt_osm_any_score={"threshold_m": 500},
            sp_distance_pt_gtfs_any_m={},
            sp_access_pt_gtfs_any_score={"threshold_m": 400},
            # No published score behind it: no walk to state.
            pop_pct_access_500m_bar_score={},
            region_population={},
        )
    )
    assert rules == {
        share("convenience"): WalkRule(distances_m=[800]),
        share("pt_any"): WalkRule(distances_m=[400, 500]),
    }


@pytest.mark.unit
def test_daily_needs_has_the_walks_of_all_its_scores() -> None:
    scored: dict[str, dict[str, Any]] = {
        "sp_access_fresh_food_market_score": {"threshold_m": 500},
        "sp_access_convenience_score": {"threshold_m": 800},
        "sp_access_pt_osm_any_score": {"threshold_m": 400},
    }
    rules = published_walk_rules(_sets(pop_pct_all_daily_needs={}, **scored))
    assert rules == {"pop_pct_all_daily_needs": WalkRule(distances_m=[400, 500, 800])}
    del scored["sp_access_convenience_score"]
    assert published_walk_rules(_sets(pop_pct_all_daily_needs={}, **scored)) == {}
