"""Tier 2 — the searches run on a renumbered routing graph and change no value.

A routing graph's node indices are the network table's row order, which is OSM
id order: a street's nodes are numbered together, but its neighbourhood is spread
over the whole index range, so a search jumps across memory at every step. The
searches (``reached_cell_means``, ``distances_from_snaps`` and legacy's capped
search) therefore run on the routing CSR renumbered by reverse Cuthill-McKee
(``_reach_layout``) and map their sources in and their answers back at their
boundary.

That is only safe if no value depends on the numbering. A distance is the smallest
sum of lengths over the paths, added in path order from the source, so it is the
same whichever node a search settles first among equals; a reach is "within the
bound", a mean is exactly rounded and a minimum is a minimum. These tests renumber
graphs every way (the layout, its reverse, at random) and require the same bits.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
import rustworkx as rx

import ghsci.indicators.builtins._accessibility_core as core
import ghsci.indicators.builtins._reach_kernel as reach_kernel
from ghsci.indicators.builtins._accessibility_core import (
    _DestSnap,
    _reach_csr_arrays,
    _reach_layout,
    distances_from_snaps,
    reached_cell_means,
)
from ghsci.indicators.methodology import resolve_methodology
from tests.unit.test_reached_cell_means import _cells, _csr

pytestmark = pytest.mark.unit

LEGACY = resolve_methodology("legacy_v4_16")
OWN = resolve_methodology("legacy_v0")


def _scrambled_grid(side: int, seed: int) -> Any:
    """A 4-connected street grid whose node indices are a random permutation of
    its positions: the worst order an id order can be."""
    rng = np.random.default_rng(seed)
    label = rng.permutation(side * side)
    graph = rx.PyGraph()
    graph.add_nodes_from(range(side * side))
    edges = []
    for i in range(side):
        for j in range(side):
            u = i * side + j
            for v in (
                u + 1 if j + 1 < side else None,
                u + side if i + 1 < side else None,
            ):
                if v is not None:
                    edges.append((int(label[u]), int(label[v]), 100.0))
    graph.add_edges_from(edges)
    return graph


def _random_graph(seed: int, *, directed: bool) -> Any:
    """Lengths from a handful of values (ties everywhere, zeros included),
    parallel streets in both directions, and isolated nodes."""
    rng = np.random.default_rng(seed)
    n = 160
    graph: Any = (
        rx.PyDiGraph(multigraph=True) if directed else rx.PyGraph(multigraph=True)
    )
    graph.add_nodes_from(range(n))
    tails = rng.integers(0, n - 10, 420)
    heads = (tails + rng.integers(1, 12, tails.size)) % (n - 10)
    lengths = rng.choice([0.0, 25.0, 25.0, 37.5, 50.0, 100.0, 0.1 + 0.2], tails.size)
    graph.add_edges_from(
        list(zip(tails.tolist(), heads.tolist(), lengths.tolist(), strict=True))
    )
    return graph


def _bandwidth(indptr: Any, indices: Any) -> int:
    rows = np.repeat(np.arange(indptr.size - 1), np.diff(indptr))
    return int(np.abs(rows - indices).max())


def _edges(indptr: Any, indices: Any, weights: Any, order: Any = None) -> list[Any]:
    rows = np.repeat(np.arange(indptr.size - 1), np.diff(indptr))
    cols = np.asarray(indices)
    if order is not None:
        rows, cols = order[rows], order[cols]
    return sorted(
        zip(rows.tolist(), cols.tolist(), np.asarray(weights).tolist(), strict=True)
    )


@pytest.mark.parametrize("directed", [False, True], ids=["symmetric", "directed"])
@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "transpose"])
def test_the_layout_is_the_same_graph_renumbered(directed: bool, reverse: bool) -> None:
    graph = _random_graph(1, directed=directed)

    layout = _reach_layout(graph, reverse=reverse)
    original = _reach_csr_arrays(graph, reverse=reverse)

    assert layout is not None and original is not None
    n = graph.num_nodes()
    assert sorted(layout.order.tolist()) == list(range(n))
    assert np.array_equal(layout.rank[layout.order], np.arange(n))
    assert _edges(layout.indptr, layout.indices, layout.weights, layout.order) == (
        _edges(*original)
    )


def test_the_layout_keeps_a_scrambled_street_grid_in_a_narrow_band() -> None:
    """Reverse Cuthill-McKee numbers the grid front by front, so every street
    joins nodes at most about one front apart."""
    side = 30
    graph = _scrambled_grid(side, seed=2)

    original = _reach_csr_arrays(graph)
    layout = _reach_layout(graph)

    assert original is not None and layout is not None
    assert _bandwidth(original[0], original[1]) > 10 * side
    assert _bandwidth(layout.indptr, layout.indices) <= 2 * side


def test_the_layout_is_built_once_per_graph_and_again_when_it_changes() -> None:
    graph = _scrambled_grid(8, seed=4)
    before = _reach_layout(graph)
    assert _reach_layout(graph) is before
    assert graph.copy().attrs is graph.attrs  # a copy shares it

    new = graph.add_node(None)
    graph.add_edge(new, 0, 10.0)
    after = _reach_layout(graph)

    assert after is not None and after is not before
    assert after.order.size == graph.num_nodes()


def test_a_graph_without_streets_has_no_layout() -> None:
    graph = rx.PyGraph()
    graph.add_nodes_from(range(3))

    assert _reach_layout(graph) is None


def _renumbered(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """Have every search use another numbering than the layout's."""

    def order(indptr: Any, indices: Any, *, symmetric: bool) -> Any:
        n = indptr.size - 1
        if how == "identity":
            return np.arange(n, dtype=np.int32)
        if how == "reversed":
            return np.arange(n, dtype=np.int32)[::-1].copy()
        return np.random.default_rng(11).permutation(n).astype(np.int32)

    monkeypatch.setattr(core, "_routing_order", order)


def _searches(graph: Any, seed: int) -> list[Any]:
    """Every search the indicators run, on ``graph``, as raw bits."""
    rng = np.random.default_rng(seed)
    n = graph.num_nodes()
    node_cells, values = _cells(n, seed)
    cell_ptr, cell_idx = _csr(node_cells)
    sources = rng.integers(0, n, 300).tolist()  # unsorted, with repeats
    means = reached_cell_means(
        graph,
        sources,
        cell_ptr=cell_ptr,
        cell_idx=cell_idx,
        values=values,
        max_distance_m=75.0,
    )
    nodes = rng.integers(0, n, (40, 2))
    offsets = rng.choice([0.0, 0.5, 12.5, 30.0, np.inf], (40, 2))
    snaps = [
        _DestSnap(int(a), int(b), float(da), float(db))
        for (a, b), (da, db) in zip(nodes, offsets, strict=True)
    ]
    own = distances_from_snaps(graph, snaps, 150.0, OWN)
    legacy = distances_from_snaps(graph, snaps, 150.0, LEGACY)
    return [np.asarray(x).view(np.uint64).copy() for x in (means, own, legacy)]


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("directed", [False, True], ids=["symmetric", "directed"])
@pytest.mark.parametrize("how", ["reversed", "random"])
def test_no_search_depends_on_the_numbering(
    monkeypatch: pytest.MonkeyPatch, seed: int, directed: bool, how: str
) -> None:
    with monkeypatch.context() as patch:
        _renumbered(patch, "identity")
        want = _searches(_random_graph(seed, directed=directed), seed)
    layout = _searches(_random_graph(seed, directed=directed), seed)
    _renumbered(monkeypatch, how)
    other = _searches(_random_graph(seed, directed=directed), seed)

    for got_layout, got_other, expected in zip(layout, other, want, strict=True):
        assert np.array_equal(got_layout, expected)
        assert np.array_equal(got_other, expected)
    assert np.isfinite(want[1].view(np.float64)).sum() > 20, "fixture reaches little"


def test_the_searches_are_handed_the_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Not merely that a layout exists: the kernel is given its CSR, and its
    sources in layout order, so neighbouring searches touch neighbouring memory."""
    graph = _scrambled_grid(12, seed=6)
    layout = _reach_layout(graph)
    assert layout is not None
    seen: dict[str, Any] = {}
    real = reach_kernel.reached_cell_means_chunk

    def spy(indptr: Any, *args: Any) -> None:
        seen["indptr"], seen["sources"] = indptr, args[-3]
        real(indptr, *args)

    monkeypatch.setattr(reach_kernel, "reached_cell_means_chunk", spy)
    n = graph.num_nodes()
    sources = list(range(n))[::-1]
    got = reached_cell_means(
        graph,
        sources,
        cell_ptr=np.arange(n + 1),
        cell_idx=np.arange(n, dtype=np.int32),
        values=np.arange(n, dtype=np.float64).reshape(-1, 1),
        max_distance_m=0.0,
    )

    assert seen["indptr"] is layout.indptr
    assert np.array_equal(seen["sources"], np.sort(layout.rank[sources]))
    # Each source reaches only itself at a zero radius: its own row, its own value.
    assert got[:, 0].tolist() == [float(s) for s in sources]
