"""The neighbourhood search must cost what the neighbourhood costs, and must
return exactly what an unbounded reference returns.

``iter_reachable_pair_blocks`` answers "which nodes lie within N metres of this
one, along the network" for every node in a city. scipy's dijkstra returns a
distance row over EVERY node in the graph per source, so its cost tracked the
size of the region: measured with the cutoff and the source count held
constant, 56 us per source at 10k nodes and 1,969 us at 624k, while the pairs
actually found stayed flat. London (622,635 nodes) spent ~25 minutes there and
held ~13 GB before the worker was killed.

The search now runs a compiled bounded Dijkstra that writes only what it
settles, so cost tracks the output. These tests pin the two properties that
make it safe to depend on: it returns the SAME pairs scipy does, and a source's
pairs never span two blocks — the invariant the density pass aggregates on.
"""

from __future__ import annotations

import numpy as np
import pytest
import rustworkx as rx

from ghsci.indicators._abort import IndicatorAbortedError, bind_abort_check
from ghsci.indicators.builtins._accessibility_core import (
    _REACH_BATCH_ENTRIES,
    _reach_csr_arrays,
    iter_reachable_pair_blocks,
)

pytestmark = [pytest.mark.unit]

CUTOFF = 300.0


def _grid(side: int, spacing: float = 100.0):
    """A street-like 4-connected grid: ``(graph, node coords)``."""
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
                edges.append((u, u + 1, spacing))
            if i + 1 < side:
                edges.append((u, u + side, spacing))
    graph.add_edges_from(edges)
    return graph, coords


def _reference_pairs(graph, sources, cutoff=CUTOFF) -> set[tuple[int, int]]:
    """scipy's answer, computed the expensive way this module used to.

    The reference deliberately does NOT share code with the implementation —
    a shared CSR builder would hide exactly the class of bug that once doubled
    every edge weight and made a 1,600 m search behave like an 800 m one.
    """
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra

    edge_list = graph.weighted_edge_list()
    rows = np.array([u for u, _, _ in edge_list], dtype=np.int32)
    cols = np.array([v for _, v, _ in edge_list], dtype=np.int32)
    data = np.array([float(w) for _, _, w in edge_list], dtype=np.float64)
    n = graph.num_nodes()
    csr = coo_matrix((data, (rows, cols)), shape=(n, n)).tocsr()
    found: set[tuple[int, int]] = set()
    for source in sources:
        distances = dijkstra(csr, directed=False, indices=int(source), limit=cutoff)
        for target in np.nonzero(distances <= cutoff)[0]:
            found.add((int(source), int(target)))
    return found


def _pairs(blocks) -> set[tuple[int, int]]:
    found: set[tuple[int, int]] = set()
    for sources, targets in blocks:
        found.update(zip(sources.tolist(), targets.tolist(), strict=True))
    return found


def test_the_kernel_finds_exactly_what_scipy_finds() -> None:
    graph, _ = _grid(30)
    sources = list(range(graph.num_nodes()))

    found = _pairs(iter_reachable_pair_blocks(graph, sources, CUTOFF))

    assert found == _reference_pairs(graph, sources)
    assert found, "the fixture must actually reach something"


def test_threads_return_the_same_pairs_as_one(monkeypatch) -> None:
    graph, _ = _grid(30)
    sources = list(range(graph.num_nodes()))

    serial = _pairs(iter_reachable_pair_blocks(graph, sources, CUTOFF, max_workers=1))
    parallel = _pairs(iter_reachable_pair_blocks(graph, sources, CUTOFF, max_workers=4))

    assert parallel == serial == _reference_pairs(graph, sources)


def test_a_source_never_spans_two_blocks(monkeypatch) -> None:
    """The invariant the density pass aggregates on. With the block shrunk to a
    few hundred pairs the search must still roll a source back whole rather than
    splitting it, or per-block means would silently be computed over a fraction
    of a source's neighbourhood."""
    monkeypatch.setattr(
        "ghsci.indicators.builtins._accessibility_core._REACH_BATCH_ENTRIES", 200
    )
    graph, _ = _grid(30)
    sources = list(range(graph.num_nodes()))

    seen: dict[int, int] = {}
    blocks = 0
    for index, (block_sources, _) in enumerate(
        iter_reachable_pair_blocks(graph, sources, CUTOFF, max_workers=1)
    ):
        blocks = index + 1
        for source in np.unique(block_sources).tolist():
            assert source not in seen, (
                f"source {source} appears in block {index} and block {seen[source]}"
            )
            seen[source] = index

    assert blocks > 1, "the fixture must actually split into several blocks"
    assert len(seen) == len(sources)


def test_a_block_keeps_its_sources_ascending() -> None:
    graph, _ = _grid(20)
    sources = list(range(graph.num_nodes()))

    for block_sources, _ in iter_reachable_pair_blocks(
        graph, sources, CUTOFF, max_workers=1
    ):
        assert np.all(np.diff(block_sources) >= 0)


def test_an_edgeless_graph_still_reports_each_source_reaching_itself() -> None:
    graph = rx.PyGraph()
    graph.add_nodes_from(range(3))

    found = _pairs(iter_reachable_pair_blocks(graph, [0, 2], CUTOFF))

    assert found == {(0, 0), (2, 2)}


def test_no_sources_searches_nothing() -> None:
    graph, _ = _grid(10)

    assert list(iter_reachable_pair_blocks(graph, [], CUTOFF)) == []


def test_an_edge_stored_in_both_directions_is_not_double_weighted() -> None:
    """The bug that made an early benchmark of this kernel look 5x too good:
    summing duplicate CSR entries doubles every weight, turning a 1,600 m search
    into an 800 m one. Collapsing by minimum is what keeps a duplicated edge
    from changing the answer."""
    graph = rx.PyGraph(multigraph=True)
    graph.add_nodes_from(range(3))
    graph.add_edges_from([(0, 1, 200.0), (1, 0, 200.0), (1, 2, 200.0)])

    indptr, indices, weights = _reach_csr_arrays(graph)

    assert weights.tolist() == [200.0] * 4  # 0-1, 1-0, 1-2, 2-1 — none doubled
    found = _pairs(iter_reachable_pair_blocks(graph, [0], 400.0))
    assert found == {(0, 0), (0, 1), (0, 2)}  # 2 is exactly 400 m away


def test_the_cached_adjacency_is_rebuilt_when_the_graph_changes() -> None:
    """The distance producers mutate their graph copy — they add a super-source
    node and edges to it — so a CSR cached against the earlier shape would route
    over a graph that no longer exists. The signature is what catches that."""
    graph, _ = _grid(10)
    before = _reach_csr_arrays(graph)
    assert _reach_csr_arrays(graph) is before  # cached, not rebuilt

    super_source = graph.add_node(graph.num_nodes())
    graph.add_edge(super_source, 0, 10.0)
    after = _reach_csr_arrays(graph)

    assert after is not before
    assert after[0].size == graph.num_nodes() + 1  # indptr covers the new node
    found = _pairs(iter_reachable_pair_blocks(graph, [super_source], CUTOFF))
    assert (super_source, 0) in found


def test_a_source_too_big_for_a_block_is_reported_not_truncated(monkeypatch) -> None:
    """Silently dropping the overflow would corrupt every value derived from
    that source, so the search refuses instead."""
    monkeypatch.setattr(
        "ghsci.indicators.builtins._accessibility_core._REACH_BATCH_ENTRIES", 4
    )
    graph, _ = _grid(10)

    with pytest.raises(RuntimeError, match="more than one block holds"):
        list(iter_reachable_pair_blocks(graph, list(range(20)), CUTOFF))


def test_the_default_block_is_unchanged() -> None:
    """Guards the constant the density pass's memory ceiling is derived from."""
    assert _REACH_BATCH_ENTRIES == 4_000_000


# ---- cooperative cancellation ---------------------------------------------


def test_cancellation_lands_between_blocks(monkeypatch) -> None:
    """A cancelled run must stop a mid-computation search at the next block
    boundary — this iterator is the multi-minute path that used to drain to
    completion after cancellation (the two-hour-wedge failure class)."""
    monkeypatch.setattr(
        "ghsci.indicators.builtins._accessibility_core._REACH_BATCH_ENTRIES", 200
    )
    graph, _ = _grid(30)
    sources = list(range(graph.num_nodes()))

    cancelled = False
    with bind_abort_check(lambda: cancelled):
        blocks = iter_reachable_pair_blocks(graph, sources, CUTOFF, max_workers=1)
        assert next(blocks) is not None  # not cancelled yet: blocks flow
        cancelled = True
        with pytest.raises(IndicatorAbortedError):
            next(blocks)


def test_cancellation_releases_the_search_threads(monkeypatch) -> None:
    """Aborting the threaded search must not leave producers wedged on a full
    queue holding their buffers — the consumer's teardown drains and joins."""
    import threading
    import time

    monkeypatch.setattr(
        "ghsci.indicators.builtins._accessibility_core._REACH_BATCH_ENTRIES", 200
    )
    graph, _ = _grid(30)
    sources = list(range(graph.num_nodes()))

    with bind_abort_check(lambda: True):
        with pytest.raises(IndicatorAbortedError):
            next(iter_reachable_pair_blocks(graph, sources, CUTOFF, max_workers=4))

    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        if not any(
            t.name == "reach-search" and t.is_alive() for t in threading.enumerate()
        ):
            break
        time.sleep(0.05)
    assert not any(
        t.name == "reach-search" and t.is_alive() for t in threading.enumerate()
    ), "search threads survived the abort"


def test_an_unbound_probe_changes_nothing() -> None:
    """Direct kernel unit calls never bind a probe; the search must behave
    exactly as before the abort seam existed."""
    graph, _ = _grid(10)
    sources = list(range(graph.num_nodes()))
    assert _pairs(iter_reachable_pair_blocks(graph, sources, CUTOFF)) == (
        _reference_pairs(graph, sources)
    )
