"""The neighbourhood search must cost what the neighbourhood costs.

``iter_reachable_pair_blocks`` answers "which nodes lie within N metres of this
one, along the network" for every node in a city. scipy's dijkstra returns a
distance row over EVERY node in the graph per source, so the whole-graph form
charges each source for the size of the region: measured with the cutoff and
the source count held constant, 56 µs per source at 10k nodes and 1,969 µs at
624k, while the pairs actually found stayed flat. London (622,635 nodes) spent
~25 minutes there and held ~13 GB before the worker was killed.

Tiling searches a subgraph — the source's tile plus a halo — so the cost tracks
the neighbourhood instead. These tests pin the property that makes it safe to
swap in: it returns the SAME pairs, not merely similar ones.
"""

from __future__ import annotations

import numpy as np
import pytest
import rustworkx as rx

from ghsci.indicators.builtins._accessibility_core import (
    _halo_slack,
    _iter_local_pair_blocks,
    _iter_whole_graph_pair_blocks,
    _reach_edge_arrays,
    iter_reachable_pair_blocks,
)

pytestmark = [pytest.mark.unit]

CUTOFF = 300.0


def _grid(side: int, spacing: float = 100.0, jitter: float = 0.0):
    """A street-like 4-connected grid: ``(graph, node coords)``.

    ``jitter`` shortens edges relative to the distance their endpoints span,
    which is what real data does (lengths and coordinates come from different
    computations) and what the halo has to survive.
    """
    graph = rx.PyGraph()
    graph.add_nodes_from(range(side * side))
    coords = np.array(
        [(j * spacing, i * spacing) for i in range(side) for j in range(side)],
        dtype=float,
    )
    edges = []
    for i in range(side):
        for j in range(side):
            u = i * side + j
            if j + 1 < side:
                edges.append((u, u + 1, spacing * (1.0 - jitter)))
            if i + 1 < side:
                edges.append((u, u + side, spacing * (1.0 - jitter)))
    graph.add_edges_from(edges)
    return graph, coords


def _pairs(blocks) -> set[tuple[int, int]]:
    found: set[tuple[int, int]] = set()
    for sources, targets in blocks:
        found.update(zip(sources.tolist(), targets.tolist(), strict=True))
    return found


def _both(graph, coords, sources, cutoff=CUTOFF, workers=1):
    edges = _reach_edge_arrays(graph)
    n = graph.num_nodes()
    whole = _pairs(
        _iter_whole_graph_pair_blocks(
            edges, sources=sources, n_nodes=n, max_distance_m=cutoff
        )
    )
    local = _pairs(
        _iter_local_pair_blocks(
            edges,
            coords=coords,
            sources=sources,
            n_nodes=n,
            max_distance_m=cutoff,
            max_workers=workers,
        )
    )
    return whole, local


def test_tiled_search_finds_exactly_the_same_pairs() -> None:
    graph, coords = _grid(40)
    sources = np.arange(graph.num_nodes(), dtype=np.int32)

    whole, local = _both(graph, coords, sources)

    assert local == whole
    assert whole, "the fixture must actually reach something"


def test_a_source_at_a_tile_boundary_still_reaches_across_it() -> None:
    """The failure tiling invites: a node whose neighbourhood lies mostly in the
    NEXT tile. Sources are taken from one tile's edge, so every pair they have
    crosses the boundary the halo is there to cover."""
    graph, coords = _grid(40)
    tile = CUTOFF * 2.0
    on_boundary = np.nonzero(np.abs(coords[:, 0] % tile) < 1e-9)[0]
    sources = on_boundary.astype(np.int32)

    whole, local = _both(graph, coords, sources)

    assert sources.size > 0
    assert local == whole


def test_the_halo_grows_when_edges_span_more_ground_than_their_length() -> None:
    """Edge weights and node coordinates disagree slightly on real data — London
    by 0.3% — and a halo of exactly the cutoff then drops genuinely reachable
    nodes (measured: 53 of 1,296,559 pairs). The halo is derived from the worst
    edge, so the shortfall is covered instead of assumed away."""
    graph, coords = _grid(40, jitter=0.05)
    edges = _reach_edge_arrays(graph)

    slack = _halo_slack(edges, coords)

    assert slack == pytest.approx(1.0 / 0.95, rel=1e-9)
    sources = np.arange(graph.num_nodes(), dtype=np.int32)
    whole, local = _both(graph, coords, sources)
    assert local == whole


def test_parallel_tiles_return_the_same_pairs_as_serial() -> None:
    graph, coords = _grid(40)
    sources = np.arange(graph.num_nodes(), dtype=np.int32)

    whole, parallel = _both(graph, coords, sources, workers=3)

    assert parallel == whole


def test_a_small_graph_keeps_the_whole_graph_search() -> None:
    """Tiling below the threshold would pay bookkeeping for nothing, so the
    public entry point must still answer identically there."""
    graph, coords = _grid(20)
    sources = list(range(graph.num_nodes()))

    tiled_entry = _pairs(
        iter_reachable_pair_blocks(graph, sources, CUTOFF, node_coords=coords)
    )
    whole, _ = _both(graph, coords, np.asarray(sources, dtype=np.int32))

    assert tiled_entry == whole


def test_coordinates_that_do_not_match_the_graph_are_ignored() -> None:
    """The distance producers mutate their graph copy (a super-source node), so
    coordinates taken before that no longer index it. Answering from a stale
    coordinate array would silently mis-tile; fall back instead."""
    graph, coords = _grid(20)
    graph.add_node(graph.num_nodes())
    sources = list(range(4))

    found = _pairs(
        iter_reachable_pair_blocks(graph, sources, CUTOFF, node_coords=coords)
    )

    expected = _pairs(
        _iter_whole_graph_pair_blocks(
            _reach_edge_arrays(graph),
            sources=np.asarray(sources, dtype=np.int32),
            n_nodes=graph.num_nodes(),
            max_distance_m=CUTOFF,
        )
    )
    assert found == expected


def test_an_edgeless_graph_still_reports_each_source_reaching_itself() -> None:
    graph = rx.PyGraph()
    graph.add_nodes_from(range(3))
    coords = np.zeros((3, 2), dtype=float)

    found = _pairs(
        iter_reachable_pair_blocks(graph, [0, 2], CUTOFF, node_coords=coords)
    )

    assert found == {(0, 0), (2, 2)}
