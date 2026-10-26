"""The neighbourhood-density search on the routing layout, at metro scale.

A routing graph's node indices are OSM id order: a street's nodes are numbered
together, but the streets of a neighbourhood are numbered years apart. Here one
synthetic graph shaped like London's network (617k nodes): a 780 x 780 lattice,
608,400 nodes, a quarter of its streets removed, lengths of 35 m x U(0.8, 1.4),
numbered like OSM ids (runs of eight nodes along a street, the runs in random
order); one cell per 3 x 3 junctions; 20,000 sources at 1,000 m, on one thread.
``reached_cell_means`` runs once in the graph's own numbering and once on the
routing layout (reverse Cuthill-McKee), with the same bits.

The ratio is gated, not a stored time. On the review machine (4 shared vCPUs):
5.4 s in the graph's numbering, 2.9 s on the layout. On Las Palmas (12k nodes,
which fit in cache either way) the two take the same time.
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
RUN = 8
SOURCES = 20_000
RADIUS_M = 1_000.0


def _city() -> tuple[Any, Any, Any, Any, Any]:
    rng = np.random.default_rng(7)
    n = SIDE * SIDE
    grid = np.arange(n).reshape(SIDE, SIDE)
    tails = np.concatenate([grid[:, :-1].ravel(), grid[:-1, :].ravel()])
    heads = np.concatenate([grid[:, 1:].ravel(), grid[1:, :].ravel()])
    kept = rng.random(tails.size) > 0.25
    tails, heads = tails[kept], heads[kept]
    lengths = 35.0 * rng.uniform(0.8, 1.4, tails.size)
    # OSM-like ids: consecutive along a run of a street, runs in random order.
    row, col = np.divmod(np.arange(n), SIDE)
    runs = row * -(-SIDE // RUN) + col // RUN
    key = rng.permutation(runs.max() + 1)[runs] * RUN + col % RUN
    label = np.empty(n, dtype=np.int64)
    label[np.argsort(key, kind="stable")] = np.arange(n)
    graph = rx.PyGraph(multigraph=False, attrs={})
    graph.add_nodes_from([None] * n)
    graph.add_edges_from(
        list(
            zip(
                label[tails].tolist(),
                label[heads].tolist(),
                lengths.tolist(),
                strict=True,
            )
        )
    )
    cell = np.empty(n, dtype=np.int32)
    cell[label] = (row // 3) * (-(-SIDE // 3)) + col // 3
    values = rng.uniform(0.0, 100.0, (int(cell.max()) + 1, 2))
    sources = rng.choice(n, SOURCES, replace=False)
    return graph, np.arange(n + 1), cell, values, sources


def test_the_density_search_is_faster_on_the_layout(
    benchmark: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph, cell_ptr, cell_idx, values, sources = _city()

    def search() -> Any:
        return core.reached_cell_means(
            graph,
            sources,
            cell_ptr=cell_ptr,
            cell_idx=cell_idx,
            values=values,
            max_distance_m=RADIUS_M,
            max_workers=1,
        )

    with monkeypatch.context() as patch:
        patch.setattr(
            core,
            "_routing_order",
            lambda indptr, indices, *, symmetric: np.arange(
                indptr.size - 1, dtype=np.int32
            ),
        )
        search()  # compile or cache load, and the CSR, untimed
        started = time.perf_counter()
        want = search()
        own_s = time.perf_counter() - started
    graph.attrs.clear()
    core._reach_layout(graph)  # built once per run and cached, untimed
    timed: dict[str, float] = {}

    def on_layout() -> Any:
        started = time.perf_counter()
        means = search()
        timed["layout_s"] = time.perf_counter() - started
        return means

    got = benchmark.pedantic(on_layout, rounds=1, iterations=1)
    speedup = own_s / timed["layout_s"]
    benchmark.extra_info.update(
        nodes=graph.num_nodes(), sources=SOURCES, own_order_s=own_s, speedup=speedup
    )

    assert np.array_equal(got.view(np.uint64), want.view(np.uint64))
    assert speedup >= 1.3, f"own order {own_s:.2f}s, layout {timed['layout_s']:.2f}s"
