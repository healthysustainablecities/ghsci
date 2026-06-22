"""End-to-end *production* parity: the per-sample-point distances + densities
OUR pipeline PRODUCES (sample-point generation → two-node Dijkstra distances →
neighbourhood densities, in the legacy regime) vs legacy's produced values.

This is fundamentally different from ``test_las_palmas_indicators_parity.py``,
which feeds legacy's OWN pre-computed distances/densities into our formula
kernels (formula parity). Here we compare the numbers our *production* layer
emits — the gap the legacy-parity work in ``accessibility.py`` /
``sample_point.py`` targets.

How it runs
-----------
A full v2 Las Palmas apply + producer sweep is ~minutes, so this test does NOT
run it inline. It consumes the artifact written by::

    GHSCI_RUN_INDICATORS=all python scripts/run_las_palmas_apply.py

at ``reports/las_palmas/sample_point_metrics.csv`` (one row per sample point:
lon/lat + every ``sp_distance_*_m`` / ``sp_local_nh_avg_*`` value, produced with
``accessibility.sample_point_snap="two_node_interpolation"`` etc.). The test
skips with instructions if the artifact is absent.

Status (measured 2026-06-14, after the region-boundary + reciprocal-edge fixes)
-------------------------------------------------------------------------------
The two-node interpolation core is unit-tested in
``tests/unit/test_accessibility_producers.py`` (coincident / distant / MIN /
weighted-mean). End-to-end, two fixes closed most of the gap: (1) the **region
boundary** — legacy clips to ``urban_study_region`` = admin ∩ GHS-UCDB
(62.99 km²), and v2 now pre-intersects to it (``_build_urban_study_region``;
the raw GHS-UCDB polygon at 111.6 km² overshot 1.77x); (2) the **reciprocal-edge
collapse** in ``SamplePointLoader`` (osmnx stores each two-way street twice →
the directed walk double-sampled). Result:

* **Access rate (≤500 m)** — now within ~6 pp of legacy across all categories
  (was +13..+45 pp). ``test_per_category_access_rate_matches_legacy`` ASSERTS this.
* **Population density (median)** — now ~1.08x legacy (was 0.79x).
  ``test_pop_density_median_matches_legacy`` ASSERTS this.
* **Sample-point count** — now ~1.14x legacy (was 2.06x); the residual is the
  genuine pyrosm-vs-osmnx edge/node difference.

Residual gap, from the **pyrosm-vs-osmnx network reader density**, a separate
workstream out of scope here:

* **Intersection density (median)** — ~0.71x legacy.
  ``test_intersection_density_median_matches_legacy`` remains ``xfail``.

Run with::

    pytest -m parity tests/parity/test_las_palmas_sample_point_production_parity.py
"""

from __future__ import annotations

from pathlib import Path

import pytest

# Per-function markers (this module mixes both kinds): the structural
# well-formedness guard is `parity_harness` (no legacy comparison); the three
# distribution checks compare v2 production output against legacy reference
# values, so they are `parity`.

# Produced artifact (written by scripts/run_las_palmas_apply.py).
_METRICS_CSV = (
    Path(__file__).resolve().parents[2]
    / "reports"
    / "las_palmas"
    / "sample_point_metrics.csv"
)

# our producer slug → legacy indicators_sample_points column (raw distance, m).
_DISTANCE_PAIRS = [
    ("sp_distance_fresh_food_market_m", "sp_nearest_node_fresh_food_market"),
    ("sp_distance_convenience_m", "sp_nearest_node_convenience"),
    ("sp_distance_public_transport_osm_m", "sp_nearest_node_pt_osm_any"),
    ("sp_distance_public_open_space_any_m", "sp_nearest_node_public_open_space_any"),
    ("sp_distance_pt_stop_m", "sp_nearest_node_pt_gtfs_any"),
]
_DENSITY_COLS = [
    "sp_local_nh_avg_pop_density",
    "sp_local_nh_avg_intersection_density",
]
_THRESHOLD_M = 500.0


@pytest.fixture(scope="module")
def produced_metrics() -> object:
    """The per-sample-point producer metrics CSV — skip the suite if it hasn't
    been generated yet (the full apply is too slow to run inline)."""
    import pandas as pd

    if not _METRICS_CSV.exists():
        pytest.skip(
            "Per-sample-point metrics not found at "
            f"{_METRICS_CSV}. Generate it first:\n"
            "  GHSCI_RUN_INDICATORS=all python scripts/run_las_palmas_apply.py"
        )
    return pd.read_csv(_METRICS_CSV)


@pytest.mark.parity_harness
def test_produced_metrics_are_well_formed(produced_metrics: object) -> None:
    """The production layer ran and emitted structurally valid per-sample-point
    rows: a non-trivial count, both density columns, every distance column, and
    no negative distances/densities. This holds regardless of legacy parity and
    guards against the producers silently emitting garbage."""
    import numpy as np

    df = produced_metrics
    assert len(df) > 1000, f"implausibly few sample points: {len(df)}"
    for col in _DENSITY_COLS:
        assert col in df.columns, f"missing density column {col}"
        vals = df[col].to_numpy(dtype=float)
        finite = vals[np.isfinite(vals)]
        assert (finite >= 0).all(), f"{col} has negative values"
    for ours, _legacy in _DISTANCE_PAIRS:
        assert ours in df.columns, f"missing distance column {ours}"
        vals = df[ours].to_numpy(dtype=float)
        finite = vals[np.isfinite(vals)]
        assert (finite >= 0).all(), f"{ours} has negative distances"


@pytest.mark.parity
def test_per_category_access_rate_matches_legacy(
    produced_metrics: object, legacy_sample_points: object
) -> None:
    """Fraction of sample points with a destination within 500 m — the
    network-robust headline of access parity (it's what flows to the binary
    ``sp_access_*_score`` under the default ``scoring="binary"``). Compared
    distributionally (the point sets differ in size); within 10 percentage points
    per category after the region-boundary fix (measured −2.7..−7.1 pp)."""
    import numpy as np

    ours = produced_metrics
    legacy = legacy_sample_points
    failures = []
    for our_col, legacy_col in _DISTANCE_PAIRS:
        od = ours[our_col].to_numpy(dtype=float)
        our_rate = float(np.nanmean((od <= _THRESHOLD_M).astype(float)))
        ld = legacy[legacy_col].replace(-999, np.nan).to_numpy(dtype=float)
        legacy_rate = float(np.nanmean((ld <= _THRESHOLD_M).astype(float)))
        delta_pp = 100.0 * (our_rate - legacy_rate)
        if abs(delta_pp) > 10.0:
            failures.append(
                f"{our_col}: ours={our_rate:.3f} legacy={legacy_rate:.3f} "
                f"Δ={delta_pp:+.1f}pp"
            )
    assert not failures, "access-rate parity outside ±10pp:\n  " + "\n  ".join(failures)


def _median_ratio(ours: object, legacy: object, col: str) -> float:
    import numpy as np

    our_med = float(np.nanmedian(ours[col].to_numpy(dtype=float)))
    legacy_med = float(np.nanmedian(legacy[col].to_numpy(dtype=float)))
    return our_med / legacy_med if legacy_med else float("inf")


@pytest.mark.parity
def test_pop_density_median_matches_legacy(
    produced_metrics: object, legacy_sample_points: object
) -> None:
    """Median neighbourhood population density within 15% of legacy (measured
    ~1.06x after the region-boundary fix)."""
    ratio = _median_ratio(
        produced_metrics, legacy_sample_points, "sp_local_nh_avg_pop_density"
    )
    assert 0.85 <= ratio <= 1.15, f"pop-density median ratio {ratio:.3f} outside ±15%"


@pytest.mark.parity
@pytest.mark.xfail(
    reason=(
        "Intersection-density median is ~0.71x legacy — a residual from the "
        "pyrosm-vs-osmnx network reader (denser graph, different intersection "
        "clustering) + metric_regular grid-cell geometry, NOT the two-node "
        "interpolation (unit-tested separately). Will XPASS once network-reader "
        "parity closes."
    ),
    strict=False,
)
def test_intersection_density_median_matches_legacy(
    produced_metrics: object, legacy_sample_points: object
) -> None:
    """Median neighbourhood intersection density within 15% of legacy."""
    ratio = _median_ratio(
        produced_metrics,
        legacy_sample_points,
        "sp_local_nh_avg_intersection_density",
    )
    assert 0.85 <= ratio <= 1.15, (
        f"intersection-density median ratio {ratio:.3f} outside ±15%"
    )
