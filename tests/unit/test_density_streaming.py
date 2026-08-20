"""The density pass must not hold the whole reachability relation.

``_densities_for_nodes`` answers "mean density over the DISTINCT grid cells
within the buffer" for every node. The pairs it reduces are ~7,978 per source
on a dense city, so binding them all at once is 220 MB at Turin's 27.6 M but
~40 GB at London's 4.97 BILLION (622,635 sources) — the allocation that killed
the London worker at 13.4 GB before it finished collecting.

Aggregating per block is exact because a source's pairs never span two blocks
(the block iterator groups each source into exactly one chunk of one tile), and
``math.fsum`` is order-independent, so the published double is unchanged.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest
import rustworkx as rx

from ghsci.indicators.builtins.accessibility import _densities_for_nodes

pytestmark = [pytest.mark.unit]


class _CountingScratch:
    """Records how many times the pair relation is bound, so a future rewrite
    that goes back to one big bind fails here rather than in production."""

    def __init__(self) -> None:
        from ghsci.storage.duckdb.scratch import DuckdbAnalyticalScratch

        self.inner = DuckdbAnalyticalScratch()
        self.reach_binds = 0
        self.max_rows_bound = 0

    def register(self, name: str, table: Any) -> None:
        if name == "_reach":
            self.reach_binds += 1
            self.max_rows_bound = max(self.max_rows_bound, table.num_rows)
        self.inner.register(name, table)

    def arrow(self, sql: str) -> Any:
        return self.inner.arrow(sql)


def _grid_city(side: int, spacing: float = 100.0, cell_m: float = 300.0):
    graph = rx.PyGraph(multigraph=False)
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
                edges.append((u, u + 1, spacing))
            if i + 1 < side:
                edges.append((u, u + side, spacing))
    graph.add_edges_from(edges)
    keys = np.floor(coords / cell_m).astype(np.int64)
    unique, inverse = np.unique(keys, axis=0, return_inverse=True)
    inverse = np.ravel(inverse)
    node_to_cells = {int(n): [int(inverse[n])] for n in range(len(coords))}
    rng = np.random.default_rng(0)
    return (
        graph,
        coords,
        node_to_cells,
        rng.random(len(unique)) * 12345.678,
        rng.random(len(unique)) * 987.654,
    )


class _Ctx:
    def __init__(self, graph: Any, coords: Any) -> None:
        self.rx_graph = graph
        self.kdtree = type("_KD", (), {"data": coords})()


def _reference(node_to_cells, pop, inten, graph, buffer_m, nodes):
    """Independent oracle: per node, mean over the distinct cells of the nodes
    within ``buffer_m``, computed straight from a fresh Dijkstra."""
    from ghsci.indicators.builtins._accessibility_core import _reachable_nodes_batch

    reached = _reachable_nodes_batch(graph, list(nodes), buffer_m)
    out = {}
    for node in nodes:
        cells = sorted(
            {c for target in reached[int(node)] for c in node_to_cells.get(target, ())}
        )
        if not cells:
            out[int(node)] = (0.0, 0.0)
            continue
        out[int(node)] = (
            math.fsum(pop[c] for c in cells) / len(cells),
            math.fsum(inten[c] for c in cells) / len(cells),
        )
    return out


@pytest.mark.parametrize("batch_entries", [None, 6_000])
def test_values_match_an_independent_oracle_however_the_pairs_are_blocked(
    batch_entries: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The published values must not depend on how the search happens to chunk
    its sources — that independence is what makes per-block aggregation a safe
    substitute for one whole-relation group-by."""
    if batch_entries is not None:
        monkeypatch.setattr(
            "ghsci.indicators.builtins._accessibility_core._REACH_BATCH_ENTRIES",
            batch_entries,
        )
    graph, coords, node_to_cells, pop, inten = _grid_city(30)
    nodes = list(range(graph.num_nodes()))
    scratch = _CountingScratch()

    got = _densities_for_nodes(
        _Ctx(graph, coords),
        nodes,
        node_to_cells=node_to_cells,
        cell_pop_per_sqkm={c: float(pop[c]) for c in range(len(pop))},
        cell_int_per_sqkm={c: float(inten[c]) for c in range(len(inten))},
        buffer_m=300.0,
        scratch=scratch,
    )

    assert got == _reference(node_to_cells, pop, inten, graph, 300.0, nodes)
    # Never one relation-sized bind: what is handed to the aggregate stays
    # bounded by the batch ceiling, not by the size of the city.
    assert scratch.max_rows_bound <= max(batch_entries or 4_000_000, 1)
    if batch_entries is not None:
        # Forced into many blocks, the values above still came out identical.
        assert scratch.reach_binds > 1


def test_a_node_reaching_no_mapped_cell_scores_zero() -> None:
    graph, coords, node_to_cells, pop, inten = _grid_city(12)
    orphan = graph.add_node(None)
    coords = np.vstack([coords, [10_000.0, 10_000.0]])
    nodes = [0, orphan]

    got = _densities_for_nodes(
        _Ctx(graph, coords),
        nodes,
        node_to_cells=node_to_cells,
        cell_pop_per_sqkm={c: float(pop[c]) for c in range(len(pop))},
        cell_int_per_sqkm={c: float(inten[c]) for c in range(len(inten))},
        buffer_m=300.0,
        scratch=_CountingScratch(),
    )

    assert got[orphan] == (0.0, 0.0)
    assert got[0][0] > 0.0
