"""Tier 2 — the 25-city report reference values (parity step S5.4).

The values are verbatim legacy GHSCI constants (global-indicators 08f9614e,
``process/configuration/templates/indicators.yml:134-185``). They are pinned
here so an accidental edit of the bundled YAML fails CI; the parity log
``S5.4.md`` records the comparison against the legacy file itself.
"""

from __future__ import annotations

from ghsci.indicators import builtins  # noqa: F401  (side-effect: registers builtins)
from ghsci.indicators.builtins.walkability_benchmark import (
    Percentiles,
    Threshold,
    load_25city_reference,
)
from ghsci.indicators.registry import indicator_registry


def test_reference_keys_are_registered_indicators() -> None:
    reference = load_25city_reference()
    for slug in [*reference.access, *reference.thresholds]:
        assert slug in indicator_registry, slug


def test_access_reference_matches_legacy() -> None:
    assert load_25city_reference().access == {
        "pop_pct_access_500m_fresh_food_market_score": Percentiles(19.66, 35.18, 50.65),
        "pop_pct_access_500m_convenience_score": Percentiles(28.66, 40.09, 48.15),
        "pop_pct_access_500m_public_open_space_any_score": Percentiles(
            59.22, 84.94, 90.07
        ),
        "pop_pct_access_500m_public_open_space_large_score": Percentiles(
            24.60, 46.75, 62.81
        ),
        "pop_pct_access_500m_pt_any_score": Percentiles(63.15, 86.45, 91.40),
        "pop_pct_access_500m_pt_gtfs_freq_20_score": Percentiles(38.71, 56.71, 76.16),
    }


def test_thresholds_and_walkability_median_match_legacy() -> None:
    reference = load_25city_reference()
    assert reference.thresholds == {
        "local_nh_population_density": Threshold(">=", 5700.0),
        "local_nh_intersection_density": Threshold(">=", 100.0),
    }
    assert reference.walkability_median == -0.447735
