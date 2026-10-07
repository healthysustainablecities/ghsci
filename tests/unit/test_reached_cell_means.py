"""The neighbourhood-density search.

``reached_cell_means`` answers, for every source node, "the mean of each
per-cell value over the distinct grid cells of the nodes within N metres along
the network". It reduces inside the search.

That only stays safe if the reduction is exactly the definition, however the
sources are chunked and threaded: the reached set of an independent Dijkstra
(scipy's, on a CSR built separately), the distinct cells of those nodes, and
``math.fsum(terms) / len(terms)`` bit for bit, over the cells holding a value
in that column (NaN is unknown and skipped there only; NaN when none do).
"""

from __future__ import annotations

import math
import re
import threading
import time
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pytest
import rustworkx as rx

import ghsci.indicators.builtins._reach_kernel as reach_kernel
from ghsci.indicators._abort import IndicatorAbortedError, bind_abort_check
from ghsci.indicators.builtins._accessibility_core import (
    _reach_csr_arrays,
    reached_cell_means,
)
from ghsci.indicators.builtins.accessibility import _densities_for_nodes

pytestmark = [pytest.mark.unit]

CUTOFF = 300.0


def _grid(side: int, *, directed: bool = False, spacing: float = 100.0) -> Any:
    """A street-like 4-connected grid; ``directed`` keeps only one direction
    of every third street, as one-way arcs."""
    graph: Any = rx.PyDiGraph() if directed else rx.PyGraph()
    graph.add_nodes_from(range(side * side))
    edges = []
    for i in range(side):
        for j in range(side):
            u = i * side + j
            for v in (
                u + 1 if j + 1 < side else None,
                u + side if i + 1 < side else None,
            ):
                if v is None:
                    continue
                edges.append((u, v, spacing))
                if directed and (u + v) % 3:
                    edges.append((v, u, spacing))
    graph.add_edges_from(edges)
    return graph


def _cells(n_nodes: int, seed: int) -> tuple[list[list[int]], Any]:
    """A node -> cells map with unmapped nodes, one-cell nodes and multi-cell
    nodes, and two value columns whose magnitudes make naive summation drift."""
    rng = np.random.default_rng(seed)
    n_cells = max(1, n_nodes // 4)
    node_cells = [
        sorted({int(c) for c in rng.integers(0, n_cells, size=int(k))})
        for k in rng.choice([0, 1, 1, 1, 2, 3], size=n_nodes)
    ]
    values = np.column_stack(
        [
            np.where(rng.random(n_cells) < 0.5, rng.random(n_cells) * 0.3, 4.5e4)
            * rng.random(n_cells),
            rng.normal(0.0, 1e6, n_cells),  # signed: cancellation
        ]
    )
    return node_cells, values


def _csr(node_cells: list[list[int]]) -> tuple[Any, Any]:
    cell_ptr = np.zeros(len(node_cells) + 1, dtype=np.int64)
    cell_ptr[1:] = np.cumsum([len(cells) for cells in node_cells])
    cell_idx = np.array([c for cells in node_cells for c in cells], dtype=np.int32)
    return cell_ptr, cell_idx


def _definition(
    graph: Any, sources: list[int], node_cells: list[list[int]], values: Any
) -> Any:
    """The expensive way: scipy's Dijkstra per source on a CSR built here,
    not by the code under test (a shared builder would hide exactly the bug
    that once doubled every edge weight), then Python sets and math.fsum."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra

    edges = graph.weighted_edge_list()
    n = graph.num_nodes()
    csr = coo_matrix(
        (
            [float(w) for _, _, w in edges],
            ([u for u, _, _ in edges], [v for _, v, _ in edges]),
        ),
        shape=(n, n),
    ).tocsr()
    directed = isinstance(graph, rx.PyDiGraph)
    out = np.full((len(sources), values.shape[1]), np.nan)
    for row, source in enumerate(sources):
        distances = dijkstra(csr, directed=directed, indices=source, limit=CUTOFF)
        cells = {
            c for node in np.flatnonzero(distances <= CUTOFF) for c in node_cells[node]
        }
        for column in range(values.shape[1]):
            terms = [
                float(values[c, column])
                for c in cells
                if not math.isnan(values[c, column])
            ]
            if terms:
                out[row, column] = math.fsum(terms) / len(terms)
    return out


def _means(
    graph: Any, sources: list[int], node_cells: Any, values: Any, **kw: Any
) -> Any:
    cell_ptr, cell_idx = _csr(node_cells)
    return reached_cell_means(
        graph,
        sources,
        cell_ptr=cell_ptr,
        cell_idx=cell_idx,
        values=values,
        max_distance_m=CUTOFF,
        **kw,
    )


@pytest.mark.parametrize("directed", [False, True], ids=["symmetric", "directed"])
def test_every_value_is_the_definition(directed: bool) -> None:
    """Including nodes exactly CUTOFF away (the grid spacing divides it), which
    an exclusive bound would drop."""
    graph = _grid(20, directed=directed)
    sources = list(range(graph.num_nodes()))
    node_cells, values = _cells(graph.num_nodes(), seed=3)

    got = _means(graph, sources, node_cells, values)

    assert np.array_equal(
        got, _definition(graph, sources, node_cells, values), equal_nan=True
    )
    assert np.count_nonzero(got[:, 0]) > len(sources) // 2, "fixture reaches little"


def test_chunks_and_threads_do_not_change_a_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "ghsci.indicators.builtins._accessibility_core._REACH_CHUNK_SOURCES", 7
    )
    graph = _grid(20)
    sources = list(range(graph.num_nodes()))[::-1]  # any order, any chunking
    node_cells, values = _cells(graph.num_nodes(), seed=5)

    serial = _means(graph, sources, node_cells, values, max_workers=1)
    threaded = _means(graph, sources, node_cells, values, max_workers=4)

    assert np.array_equal(serial, threaded, equal_nan=True)
    assert np.array_equal(
        serial, _definition(graph, sources, node_cells, values), equal_nan=True
    )


def test_a_node_reaching_no_mapped_cell_is_unknown_not_zero() -> None:
    """Nothing reached is no evidence of an empty neighbourhood (legacy returns
    NaN too); 0 would pull the city's mean and spread of densities down."""
    graph = _grid(6)
    orphan = graph.add_node(None)
    node_cells: list[list[int]] = [[0]] * (graph.num_nodes() - 1) + [[]]

    got = _means(graph, [0, orphan], node_cells, np.array([[5.0, 7.0]]))

    assert got[0].tolist() == [5.0, 7.0]
    assert np.isnan(got[1]).all()


def test_an_unknown_value_is_skipped_in_its_own_column_only() -> None:
    """A cell whose population is unknown still counts for intersection density:
    the two columns are averaged over their own known cells."""
    graph = _grid(4)  # spacing 100 m, CUTOFF 300 m
    node_cells = [[n] for n in range(graph.num_nodes())]
    values = np.column_stack(
        [np.arange(16, dtype=float) * 10.0, np.arange(16, dtype=float)]
    )
    values[[1, 4], 0] = np.nan  # two cells next to node 0 with no population

    got = _means(graph, [0], node_cells, values)

    reached = [0, 1, 2, 3, 4, 5, 6, 8, 9, 12]  # within 300 m of node 0
    population = [values[c, 0] for c in reached if c not in (1, 4)]
    assert got[0, 0] == math.fsum(population) / len(population)
    assert got[0, 1] == math.fsum(values[reached, 1]) / len(reached)


def test_an_edgeless_graph_reaches_only_itself() -> None:
    graph = rx.PyGraph()
    graph.add_nodes_from(range(3))
    values = np.array([[1.0], [2.0], [4.0]])

    got = _means(graph, [0, 2], [[0], [1], [2]], values)

    assert got.tolist() == [[1.0], [4.0]]


def test_no_sources_searches_nothing() -> None:
    got = _means(_grid(4), [], [[0]] * 16, np.array([[1.0, 2.0]]))

    assert got.shape == (0, 2)


def test_an_edge_stored_in_both_directions_is_not_double_weighted() -> None:
    """The bug that made an early benchmark of the search look 5x too good:
    summing duplicate CSR entries doubles every weight, turning a 1,600 m
    search into an 800 m one. Collapsing by minimum is what keeps a duplicated
    edge from changing the answer."""
    graph = rx.PyGraph(multigraph=True)
    graph.add_nodes_from(range(3))
    graph.add_edges_from([(0, 1, 200.0), (1, 0, 200.0), (1, 2, 200.0)])

    _indptr, _indices, weights = _reach_csr_arrays(graph)

    assert weights.tolist() == [200.0] * 4  # 0-1, 1-0, 1-2, 2-1 — none doubled
    got = reached_cell_means(
        graph,
        [0],
        cell_ptr=np.arange(4),
        cell_idx=np.arange(3),
        values=np.array([[1.0], [2.0], [6.0]]),
        max_distance_m=400.0,
    )
    assert got.tolist() == [[3.0]]  # node 2 is exactly 400 m away, and counts


def test_the_cached_adjacency_is_rebuilt_when_the_graph_changes() -> None:
    """Producers route on copies they mutate, so a CSR cached against an
    earlier shape would route over a graph that no longer exists. The
    signature is what catches that."""
    graph = _grid(10)
    before = _reach_csr_arrays(graph)
    assert _reach_csr_arrays(graph) is before  # cached, not rebuilt

    super_source = graph.add_node(None)
    graph.add_edge(super_source, 0, 10.0)
    after = _reach_csr_arrays(graph)

    assert after is not before
    assert after[0].size == graph.num_nodes() + 1  # indptr covers the new node
    node_cells = [[0]] + [[]] * (graph.num_nodes() - 1)
    got = _means(graph, [super_source], node_cells, np.array([[9.0]]))
    assert got.tolist() == [[9.0]]


def test_the_density_map_is_read_in_any_order() -> None:
    """``_densities_for_nodes`` turns the node -> cells dict into the kernel's
    CSR: any insertion order, cell ids of any type, and a cell with no density
    entry is unknown — left out of the mean and its divisor, never a zero."""
    graph = _grid(12)
    sources = list(range(graph.num_nodes()))
    node_cells, values = _cells(graph.num_nodes(), seed=8)
    ids = [f"cell-{c}" for c in range(values.shape[0])]
    shuffled = np.random.default_rng(1).permutation(graph.num_nodes()).tolist()
    missing = set(ids[::5])

    got = _densities_for_nodes(
        cast(Any, SimpleNamespace(rx_graph=graph)),
        sources,
        node_to_cells={n: [ids[c] for c in node_cells[n]] for n in shuffled},
        cell_pop_per_sqkm={
            c: float(values[i, 0]) for i, c in enumerate(ids) if c not in missing
        },
        cell_int_per_sqkm={
            c: float(values[i, 1]) for i, c in enumerate(ids) if c not in missing
        },
        buffer_m=CUTOFF,
    )

    values[::5] = np.nan
    expected = _definition(graph, sources, node_cells, values)
    assert np.array_equal(
        np.array([got[n] for n in sources]), expected[sources], equal_nan=True
    )


# ---- the port of math.fsum -------------------------------------------------


def _fsum_cases() -> list[list[float]]:
    rng = np.random.default_rng(20260930)
    tiny = 5e-324
    cases: list[list[float]] = [
        [],
        [-0.0],
        [0.0, -0.0],
        [1e16, 1.0, -1e16],
        [1e-16, 1.0, 1e16],  # the half-even fix-up across partials
        [1.0, 1e100, 1.0, -1e100],
        [2.0**k for k in range(-1074, 1024, 7)],  # many partials
        [tiny, -tiny, tiny, 1.0, -1.0],
        [0.1] * 10,
        [1.7976931348623157e308, -1.7976931348623157e308, 1.0],
        [math.inf, 1.0],
        [-math.inf, -math.inf, 3.0],
        [math.nan, 1.0],
        [math.inf, math.nan],
    ]
    for _ in range(300):
        size = int(rng.integers(1, 400))
        scale = 10.0 ** rng.integers(-300, 300, size=size)
        cases.append((rng.normal(size=size) * scale).tolist())
        cases.append(
            np.concatenate(
                [rng.random(size // 2) * 50.0, rng.random(size - size // 2) * 45_000.0]
            ).tolist()
        )
    return cases


def _port(terms: list[float]) -> float:
    values = np.array(terms, dtype=np.float64).reshape(-1, 1)
    cells = np.arange(len(terms), dtype=np.int32)[::-1].copy()  # any order
    return float(reach_kernel.fsum_cells(values, cells, len(terms), 0, np.empty(2098)))


def _same(a: float, b: float) -> bool:
    if math.isnan(a) or math.isnan(b):
        return math.isnan(a) and math.isnan(b)
    return a == b and math.copysign(1.0, a) == math.copysign(1.0, b)


def test_the_fsum_port_is_math_fsum() -> None:
    for terms in _fsum_cases():
        assert _same(_port(terms), math.fsum(terms)), terms[:5]


@pytest.mark.parametrize(
    "terms",
    [[1.7976931348623157e308, 1.7976931348623157e308], [math.inf, -math.inf]],
    ids=["overflow", "inf-minus-inf"],
)
def test_the_fsum_port_refuses_what_math_fsum_refuses(terms: list[float]) -> None:
    with pytest.raises((OverflowError, ValueError)) as expected:
        math.fsum(terms)
    with pytest.raises(type(expected.value), match=re.escape(str(expected.value))):
        _port(terms)


# ---- cooperative cancellation ----------------------------------------------


def _counting_chunks(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Counts kernel calls, each slowed so the abort lands while chunks are
    still queued."""
    calls: list[int] = []
    real = reach_kernel.reached_cell_means_chunk

    def counting(*args: Any) -> None:
        calls.append(1)
        time.sleep(0.01)
        real(*args)

    monkeypatch.setattr(reach_kernel, "reached_cell_means_chunk", counting)
    monkeypatch.setattr(
        "ghsci.indicators.builtins._accessibility_core._REACH_CHUNK_SOURCES", 7
    )
    return calls


def test_cancellation_lands_between_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _counting_chunks(monkeypatch)
    graph = _grid(20)
    probes = iter([False, True])

    with bind_abort_check(lambda: next(probes)):
        with pytest.raises(IndicatorAbortedError):
            _means(graph, list(range(400)), [[0]] * 400, np.ones((1, 1)), max_workers=1)

    assert len(calls) == 1


def test_cancellation_drops_queued_chunks_and_releases_the_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _counting_chunks(monkeypatch)
    graph = _grid(20)

    with bind_abort_check(lambda: True):
        with pytest.raises(IndicatorAbortedError):
            _means(graph, list(range(400)), [[0]] * 400, np.ones((1, 1)), max_workers=4)

    assert len(calls) < 400 // 7, "queued chunks ran after the abort"
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and any(
        t.name.startswith("reach-search") for t in threading.enumerate()
    ):
        time.sleep(0.05)
    assert not any(t.name.startswith("reach-search") for t in threading.enumerate())
