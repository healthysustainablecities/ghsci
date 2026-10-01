"""Intersection consolidation dissolves clusters on a thread pool; the result
must be the sequential one, bit for bit and in the same order."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import ghsci.indicators.builtins.accessibility as accessibility

pytestmark = pytest.mark.unit


def _node_table(seed: int) -> pd.DataFrame:
    """~3,000 multi-node clusters (2-9 nodes within the 12 m tolerance) plus
    isolated nodes and dead ends, scattered over a city-sized extent."""
    rng = np.random.default_rng(seed)
    centres = rng.uniform(0, 60_000, size=(3_000, 2))
    rows = []
    for x, y in centres:
        for _ in range(int(rng.integers(2, 10))):
            rows.append(
                (x + rng.normal(0, 5), y + rng.normal(0, 5), int(rng.integers(2, 5)))
            )
    rows += [(x, y, 3) for x, y in rng.uniform(0, 60_000, size=(2_000, 2))]
    rows += [(x, y, 1) for x, y in rng.uniform(0, 60_000, size=(500, 2))]  # dead ends
    frame = pd.DataFrame(rows, columns=["x", "y", "street_count"])
    return frame.sample(frac=1.0, random_state=seed).reset_index(drop=True)


@pytest.mark.parametrize("seed", [0, 1])
def test_threaded_consolidation_is_the_sequential_one(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    nodes = _node_table(seed)

    monkeypatch.setattr(accessibility, "_consolidation_workers", lambda _clusters: 1)
    sequential = accessibility._consolidate_table_intersections(nodes, 12.0)
    monkeypatch.setattr(accessibility, "_consolidation_workers", lambda _clusters: 6)
    threaded = accessibility._consolidate_table_intersections(nodes, 12.0)

    assert np.array_equal(threaded, sequential)  # same values, same order
    assert len(sequential) > 2_000


def test_small_cities_stay_on_the_calling_thread() -> None:
    assert accessibility._consolidation_workers(10) == 1
    assert (
        accessibility._consolidation_workers(
            accessibility._CONSOLIDATION_PARALLEL_MIN_CLUSTERS
        )
        >= 1
    )
