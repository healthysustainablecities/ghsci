"""M10.6.4 — Las Palmas legacy indicator-formula parity.

Three layered probes that feed legacy reference values into our
``__legacy`` kernels and verify the outputs match legacy's
published numbers EXACTLY.

This isolates **formula parity** (kernel correctness) from
**input parity** (network/distance accuracy). If these tests pass,
our kernels are 1:1 with legacy v0; any residual end-to-end
divergence traces back to upstream layers (network graph,
distances, raster aggregation), which have their own parity tests.

Layered probes:

1. **Binary access scores** — feed legacy's distance-to-destination
   columns into ``binary_access_score(threshold_m=500)``; assert
   per-sample-point output matches legacy's ``sp_access_*_score``.

2. **Daily living** — feed legacy's three binary access scores
   (fresh_food_market, convenience, pt_any) into ``sum_components``;
   assert output equals legacy's ``sp_daily_living_score`` (sum of
   the 3, integer 0-3).

3. **Within-city z-sum walkability** — feed legacy's ``pop_density``,
   ``intersection_density``, and ``daily_living`` into
   ``within_city_z_sum``; assert output matches legacy's
   ``sp_walkability_index`` exactly (or within tiny floating-point
   noise).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest

from ghsci.indicators.builtins._kernels import (
    binary_access_score,
    sum_components,
    within_city_z_sum,
)

pytestmark = pytest.mark.parity


@dataclass
class _Row:
    """Mimics the IndicatorResultRow shape kernels consume."""

    feature_id: UUID
    value_numeric: float | None
    attribute_key: str = ""
    value_json: Any | None = None
    value_type: str = "numeric"


_LEGACY_THRESHOLD_M = 500


def test_binary_access_score_matches_legacy_per_sample_point(
    legacy_sample_points: Any,
) -> None:
    """Per-SP: feed legacy's nearest-destination distance into our
    ``binary_access_score(threshold_m=500)``; result MUST equal
    legacy's published binary score column for every one of 33,613
    sample points.

    Tests the (distance → score) half of Family-1 access indicators
    — the formula is dead-simple, so any divergence here points to
    a regression in our kernel rather than a real ambiguity."""
    sp = legacy_sample_points

    pairs = [
        ("sp_nearest_node_fresh_food_market", "sp_access_fresh_food_market_score"),
        ("sp_nearest_node_convenience", "sp_access_convenience_score"),
        ("sp_nearest_node_pt_osm_any", "sp_access_pt_osm_any_score"),
        (
            "sp_nearest_node_public_open_space_any",
            "sp_access_public_open_space_any_score",
        ),
        (
            "sp_nearest_node_public_open_space_large",
            "sp_access_public_open_space_large_score",
        ),
        ("sp_nearest_node_pt_gtfs_any", "sp_access_pt_gtfs_any_score"),
        ("sp_nearest_node_pt_gtfs_freq_30", "sp_access_pt_gtfs_freq_30_score"),
        ("sp_nearest_node_pt_gtfs_freq_20", "sp_access_pt_gtfs_freq_20_score"),
    ]

    mismatches: list[str] = []
    for dist_col, score_col in pairs:
        # Vectorise via comprehension — apply pandas would re-import
        # NaN as float, but our kernel takes None for "no path" and
        # we feed it the column-as-list directly.
        kernel_scores = [
            binary_access_score(
                None if d is None or (isinstance(d, float) and d != d) else float(d),
                threshold_m=_LEGACY_THRESHOLD_M,
            )
            for d in sp[dist_col]
        ]
        legacy_scores = sp[score_col].astype(float).tolist()
        diffs = sum(
            1 for k, leg in zip(kernel_scores, legacy_scores, strict=True) if k != leg
        )
        if diffs:
            mismatches.append(f"{dist_col} -> {score_col}: {diffs} diffs / {len(sp)}")

    assert not mismatches, (
        "binary_access_score does not match legacy on these columns:\n  "
        + "\n  ".join(mismatches)
    )


def test_sum_components_matches_legacy_daily_living(
    legacy_sample_points: Any,
) -> None:
    """Family 3.2: feed legacy's three binary access scores into
    ``sum_components`` and verify the output matches legacy's
    ``sp_daily_living_score`` (integer 0-3). Tests the legacy
    composite formula `daily_living = ff + conv + pt_any`."""
    sp = legacy_sample_points

    sp_index_to_uuid = {idx: uuid4() for idx in sp.index}
    inputs_by_alias: dict[str, list[_Row]] = {
        "fresh_food_market": [
            _Row(sp_index_to_uuid[idx], float(v))
            for idx, v in sp["sp_access_fresh_food_market_score"].items()
        ],
        "convenience": [
            _Row(sp_index_to_uuid[idx], float(v))
            for idx, v in sp["sp_access_convenience_score"].items()
        ],
        "pt_any": [
            _Row(sp_index_to_uuid[idx], float(v))
            for idx, v in sp["sp_access_pt_any_score"].items()
        ],
    }

    kernel_results = {
        row.feature_id: row.value for row in sum_components(inputs_by_alias)
    }
    expected = {
        sp_index_to_uuid[idx]: float(v)
        for idx, v in sp["sp_daily_living_score"].items()
    }

    # Every SP should produce a result (no missing components).
    assert len(kernel_results) == len(expected) == len(sp)

    mismatches = sum(1 for fid, val in kernel_results.items() if val != expected[fid])
    assert mismatches == 0, (
        f"sum_components produced {mismatches} mismatches against legacy "
        f"sp_daily_living_score over {len(sp)} sample points"
    )


def test_within_city_z_sum_matches_legacy_walkability(
    legacy_sample_points: Any,
) -> None:
    """Family 3.3: feed legacy's ``pop_density``,
    ``intersection_density``, and ``daily_living`` into
    ``within_city_z_sum`` and verify the output matches legacy's
    ``sp_walkability_index`` within floating-point noise.

    The formula is sensitive to the input distribution (mean+std
    derived per-component over the whole city), so we expect
    bit-for-bit equality with legacy when fed legacy's own
    columns — both pandas and our kernel reduce to the same
    arithmetic."""
    sp = legacy_sample_points

    sp_index_to_uuid = {idx: uuid4() for idx in sp.index}

    def _rows(col: str) -> list[_Row]:
        return [_Row(sp_index_to_uuid[idx], float(v)) for idx, v in sp[col].items()]

    inputs = {
        "pop_density": _rows("sp_local_nh_avg_pop_density"),
        "intersection_density": _rows("sp_local_nh_avg_intersection_density"),
        "daily_living": _rows("sp_daily_living_score"),
    }
    # `component_aliases` maps a stable name → the alias key in
    # `inputs`. The kernel uses values() to look up rows; legacy
    # walkability sums these three components in any order (the
    # arithmetic is order-independent).
    component_aliases = {
        "pop_density": "pop_density",
        "intersection_density": "intersection_density",
        "daily_living": "daily_living",
    }

    kernel_results = {
        row.feature_id: row.value
        for row in within_city_z_sum(inputs, component_aliases=component_aliases)
    }
    expected = {
        sp_index_to_uuid[idx]: float(v) for idx, v in sp["sp_walkability_index"].items()
    }

    # All SPs covered.
    assert len(kernel_results) == len(expected) == len(sp)

    # Per-SP comparison; legacy is float32, kernel is float64. Use
    # absolute tolerance large enough for f32-vs-f64 rounding but
    # small enough to catch any formula divergence (legacy values
    # range from roughly -5 to +12).
    abs_tol = 1e-3
    big_diffs = []
    for fid, kernel_val in kernel_results.items():
        leg_val = expected[fid]
        if kernel_val is None or leg_val is None:
            continue
        diff = abs(float(kernel_val) - leg_val)
        if diff > abs_tol:
            big_diffs.append((fid, kernel_val, leg_val, diff))

    if big_diffs:
        sample = big_diffs[:5]
        msg = "\n".join(
            f"  fid={f} kernel={k:.6f} legacy={lg:.6f} diff={d:.6f}"
            for f, k, lg, d in sample
        )
        raise AssertionError(
            f"within_city_z_sum diverges from legacy sp_walkability_index "
            f"on {len(big_diffs)}/{len(sp)} SPs (abs_tol={abs_tol}). Sample:\n{msg}"
        )
