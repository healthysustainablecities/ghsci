"""``legacy_v4_16``'s nearest-destination search at metro scale.

The bounded kernel against the scipy search it replaced, both run here, on one
synthetic graph shaped like London's network (617k nodes): a 780 x 780 lattice,
608,400 nodes, with a quarter of its streets removed and lengths of 35 m x
U(0.8, 1.4); 4,000 destination end nodes with offsets up to 80 m; legacy's
500 m cap. scipy's cost is a dense row over every node per seed, so it grows
with seeds x nodes; the kernel's with the nodes within the cap.

The ratio is gated, not a stored time, since both sides run on the same
machine in the same process. On the review machine (4 shared vCPUs): scipy
33.7 s, the kernel 0.12 s, the same bits.
"""

from __future__ import annotations

import time
from typing import Any

import numpy as np
import pytest
import rustworkx as rx

import ghsci.indicators.builtins._accessibility_core as core

pytestmark = [pytest.mark.performance]

SIDE = 780
SEEDS = 4_000
CAP_M = 500.0


def _lattice() -> tuple[Any, dict[int, float]]:
    rng = np.random.default_rng(7)
    n = SIDE * SIDE
    grid = np.arange(n).reshape(SIDE, SIDE)
    tails = np.concatenate([grid[:, :-1].ravel(), grid[:-1, :].ravel()])
    heads = np.concatenate([grid[:, 1:].ravel(), grid[1:, :].ravel()])
    kept = rng.random(tails.size) > 0.25
    tails, heads = tails[kept], heads[kept]
    lengths = 35.0 * rng.uniform(0.8, 1.4, tails.size)
    graph = rx.PyGraph(multigraph=False, attrs={})
    graph.add_nodes_from([None] * n)
    graph.add_edges_from(
        list(zip(tails.tolist(), heads.tolist(), lengths.tolist(), strict=True))
    )
    seeds = rng.choice(n, SEEDS, replace=False)
    offsets = rng.uniform(0.0, 80.0, SEEDS)
    return graph, dict(zip(seeds.tolist(), offsets.tolist(), strict=True))


def test_the_bounded_search_is_scipys_a_hundred_times_faster(benchmark: Any) -> None:
    graph, seeds = _lattice()
    n = graph.num_nodes()
    core._reach_csr_arrays(graph)  # built once per run and cached, untimed
    first = dict(list(seeds.items())[:2])
    core._leg_capped_distances(graph, first, n, CAP_M)  # compile or cache load

    started = time.perf_counter()
    want = core._leg_capped_distances_scipy(graph, seeds, n, CAP_M)
    scipy_s = time.perf_counter() - started
    timed: dict[str, float] = {}

    def bounded() -> Any:
        started = time.perf_counter()
        field = core._leg_capped_distances(graph, seeds, n, CAP_M)
        timed["kernel_s"] = time.perf_counter() - started
        return field

    got = benchmark.pedantic(bounded, rounds=1, iterations=1)
    speedup = scipy_s / timed["kernel_s"]
    benchmark.extra_info.update(
        nodes=n, seeds=SEEDS, cap_m=CAP_M, scipy_s=scipy_s, speedup=speedup, **timed
    )

    assert np.array_equal(got.view(np.uint64), want.view(np.uint64))
    assert np.isfinite(got).sum() > n // 2, "fixture reaches little"
    assert speedup >= 100, f"scipy {scipy_s:.2f}s, kernel {timed['kernel_s']:.3f}s"
