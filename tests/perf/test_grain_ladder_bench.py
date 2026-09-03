"""ADR 0009 evidence: per-grain cell-count scaling + write throughput."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_raster_grid_canonical import _aoi_4326, _run


@pytest.mark.performance
def test_ladder_grain_cell_counts_and_throughput(tmp_path: Path) -> None:
    """ADR 0009's "measured before use" evidence: cell counts scale ~1/k^2
    across the ladder, and per-grain write throughput stays sane. Budgets are
    order-of-magnitude on purpose — this is a scaling record, not a race."""
    import time

    aoi = _aoi_4326(size_m=4000.0)
    counts: dict[str, int] = {}
    for name in (
        "g1_mollweide_100m",
        "g1_mollweide_200m",
        "g1_mollweide_500m",
        "g1_mollweide_1000m",
    ):
        started = time.perf_counter()
        cells, _, _ = _run(tmp_path, aoi, active_grid_name=name)
        elapsed = time.perf_counter() - started
        counts[name] = len(cells)
        assert len(cells) / max(elapsed, 1e-9) > 50, (
            f"{name}: {len(cells)} cells in {elapsed:.2f}s"
        )

    base = counts["g1_mollweide_100m"]
    for name, k in (
        ("g1_mollweide_200m", 2),
        ("g1_mollweide_500m", 5),
        ("g1_mollweide_1000m", 10),
    ):
        assert counts[name] == pytest.approx(base / k**2, rel=0.5), (
            f"{name} does not scale ~1/k^2: {counts}"
        )
