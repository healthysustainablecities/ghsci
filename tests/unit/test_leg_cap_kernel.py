"""Legacy's nearest-destination search (``legacy_v4_16``), bounded per seed.

``_leg_capped_distances`` searches from each destination end node on its own, to
the 500 m cap, in a compiled kernel that touches only the nodes within the cap.
It replaced a scipy search that returned a dense row over every node per seed,
and is only safe if every value is that search's, bit for bit: the oracle here
is the scipy search itself (``_leg_capped_distances_scipy``), on random graphs
whose lengths tie, sum differently in a different order, are zero, NaN or exactly
the cap, and however the seeds are chunked and threaded.
"""

from __future__ import annotations

import math
import threading
import time
from typing import Any
from unittest import mock

import numpy as np
import pytest
import rustworkx as rx
from hypothesis import given, settings
from hypothesis import strategies as st

import ghsci.indicators.builtins._accessibility_core as core
import ghsci.indicators.builtins._leg_cap_kernel as leg_cap_kernel
from ghsci._abort import IndicatorAbortedError, bind_abort_check

pytestmark = [pytest.mark.unit]

# Lengths that tie, that are exactly half a metre, that round differently when
# summed in another order (0.1 + 0.2 + 0.3), that are zero (of either sign), and
# that are NaN (``_routing_lengths`` keeps a NaN length) or infinite: neither of
# the last two is ever walked.
_EDGE_CASES = [0.0, -0.0, 0.1, 0.2, 0.3, 0.5, 2.5, 249.5, 250.0, 500.0]
_LENGTHS = st.one_of(
    st.sampled_from([*_EDGE_CASES, math.nan, math.inf]),
    st.floats(0.0, 600.0, allow_nan=False, allow_infinity=False),
)
# Offsets that round half to even, or only just do not.
_OFFSETS = st.one_of(
    st.sampled_from([0.0, 0.4, 0.5, 1.5, 2.5, 0.49999999999999994, 5e-324]),
    st.floats(0.0, 300.0, allow_nan=False, allow_infinity=False),
)
_CAPS = st.sampled_from([0.0, 0.3, 0.6, 1.0, 2.5, 100.0, 500.0])


def _graph(n: int, edges: list[tuple[int, int, float]], *, directed: bool) -> Any:
    graph: Any = rx.PyDiGraph() if directed else rx.PyGraph()
    graph.add_nodes_from(range(n))
    graph.add_edges_from(edges)
    return graph


def _network_distances(graph: Any, seeds: list[int]) -> list[float]:
    """Every finite distance from the seeds, unbounded: caps drawn from these
    land exactly on a node."""
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra

    csr = core._reach_csr_arrays(graph, reverse=core.is_directed_graph(graph))
    if csr is None:
        return []
    n = graph.num_nodes()
    found = dijkstra(
        csr_matrix((csr[2], csr[1], csr[0]), shape=(n, n)), directed=True, indices=seeds
    )
    return sorted(set(found[np.isfinite(found)].tolist()))


@st.composite
def _cases(draw: st.DrawFn) -> tuple[Any, dict[int, float], float]:
    n = draw(st.integers(1, 24))
    node = st.integers(0, n - 1)
    edges = draw(st.lists(st.tuples(node, node, _LENGTHS), max_size=3 * n))
    graph = _graph(n, edges, directed=draw(st.booleans()))
    seeds = draw(st.dictionaries(node, _OFFSETS, min_size=1, max_size=n))
    reached = _network_distances(graph, list(seeds))
    on_a_node = (
        st.sampled_from(reached).flatmap(
            lambda d: st.sampled_from(
                [d, max(0.0, float(np.nextafter(d, 0.0))), float(np.nextafter(d, 1e9))]
            )
        )
        if reached
        else _CAPS
    )
    cap = draw(st.one_of(_CAPS, st.floats(0.0, 700.0), on_a_node))
    return graph, seeds, cap


def _same_bits(got: Any, want: Any) -> bool:
    return bool(
        got.dtype == want.dtype == np.float64
        and got.shape == want.shape
        and np.array_equal(got.view(np.uint64), want.view(np.uint64))
    )


@settings(max_examples=400)
@given(case=_cases(), workers=st.sampled_from([1, 3]), chunk=st.integers(1, 5))
def test_every_distance_is_the_scipy_searchs_bit_for_bit(
    case: tuple[Any, dict[int, float], float], workers: int, chunk: int
) -> None:
    graph, seeds, cap = case
    n = graph.num_nodes()
    want = core._leg_capped_distances_scipy(graph, seeds, n, cap)

    with mock.patch.object(core, "_REACH_CHUNK_SOURCES", chunk):
        got = core._leg_capped_distances(graph, seeds, n, cap, max_workers=workers)

    assert _same_bits(got, want), (got.tolist(), want.tolist())
    assert not got.flags.writeable  # shared by every producer of a run


def _chain(*lengths: float) -> Any:
    """Nodes 0, 1, 2, ... in a row, joined by streets of the given lengths."""
    return _graph(
        len(lengths) + 1,
        [(i, i + 1, length) for i, length in enumerate(lengths)],
        directed=False,
    )


def _both(graph: Any, seeds: dict[int, float], cap: float) -> list[float]:
    n = graph.num_nodes()
    got = core._leg_capped_distances(graph, seeds, n, cap)
    assert _same_bits(got, core._leg_capped_distances_scipy(graph, seeds, n, cap))
    return list(got.tolist())


def test_a_distance_is_summed_from_the_seed_in_path_order() -> None:
    """(0.1 + 0.2) + 0.3 is 0.6000000000000001 and (0.3 + 0.2) + 0.1 is 0.6, so
    with a 0.6 m cap the far end is reached from one end of the street and not
    from the other. A kernel that summed a path in any other order than scipy
    does would get one of them wrong."""
    graph = _chain(0.1, 0.2, 0.3)

    assert _both(graph, {0: 0.0}, 0.6)[3] == math.inf
    assert _both(graph, {3: 0.0}, 0.6)[0] == 1.0  # 0.6, in whole metres


def test_a_node_exactly_at_the_cap_is_reached_and_one_just_past_it_is_not() -> None:
    """The scipy search explored 0.5 m past the cap and masked what lay beyond;
    the kernel stops at the cap. Neither lets 500.3 m in, nor the next double
    after 500; but 250 plus the next double after 250 is 500 in float64 (the
    sum is a tie, and rounds to even), and is in."""
    reached = _both(_chain(250.0, 250.0, 0.3), {0: 0.0}, 500.0)
    assert reached[2:] == [500.0, math.inf]
    just_past = float(np.nextafter(500.0, 1e9))
    assert _both(_chain(just_past), {0: 0.0}, 500.0)[1] == math.inf
    just_over_half = float(np.nextafter(250.0, 1e9))
    assert _both(_chain(250.0, just_over_half), {0: 0.0}, 500.0)[2] == 500.0


def test_a_street_of_no_length_is_walked() -> None:
    assert _both(_chain(0.0, 0.0, 10.0), {0: 2.5}, 500.0) == [2.0, 2.0, 2.0, 12.0]


def test_a_one_way_street_is_walked_towards_the_destination_only() -> None:
    """The search runs on the transpose: the distance at a node is the walk FROM
    it to a destination, and 0 -> 1 is one way."""
    graph = _graph(2, [(0, 1, 40.0)], directed=True)

    assert _both(graph, {1: 0.0}, 500.0) == [40.0, 0.0]
    assert _both(graph, {0: 0.0}, 500.0) == [0.0, math.inf]


def _grid(side: int) -> Any:
    rng = np.random.default_rng(11)
    edges = []
    for i in range(side):
        for j in range(side):
            u = i * side + j
            if j + 1 < side:
                edges.append((u, u + 1, float(rng.uniform(20.0, 60.0))))
            if i + 1 < side:
                edges.append((u, u + side, float(rng.uniform(20.0, 60.0))))
    return _graph(side * side, edges, directed=False)


def _seeds(graph: Any, count: int) -> dict[int, float]:
    rng = np.random.default_rng(12)
    nodes = rng.choice(graph.num_nodes(), count, replace=False)
    return dict(
        zip(nodes.tolist(), rng.uniform(0.0, 80.0, count).tolist(), strict=True)
    )


def test_chunks_and_threads_do_not_change_a_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(core, "_REACH_CHUNK_SOURCES", 7)
    graph = _grid(30)
    seeds = _seeds(graph, 120)  # 18 chunks
    n = graph.num_nodes()

    serial = core._leg_capped_distances(graph, seeds, n, 100.0, max_workers=1)
    threaded = core._leg_capped_distances(graph, seeds, n, 100.0, max_workers=4)

    assert _same_bits(serial, threaded)
    assert _same_bits(serial, core._leg_capped_distances_scipy(graph, seeds, n, 100.0))
    assert 0 < np.isfinite(serial).sum() < n, "fixture reaches all or nothing"


def _refuse(*_: Any) -> None:
    raise AssertionError("searched")


@pytest.mark.parametrize(
    ("edges", "seeds", "cap"),
    [
        ([(0, 1, 10.0)], {0: 0.0}, -0.25),  # a negative cap
        ([(0, 1, 10.0)], {0: 0.0}, math.nan),
        ([(0, 1, 10.0)], {0: math.nan}, 500.0),  # an offset that is not finite
        ([], {0: 4.6, 2: 1.0}, 500.0),  # no street at all
    ],
    ids=["negative-cap", "nan-cap", "nan-offset", "no-edge"],
)
def test_outside_the_kernels_domain_the_scipy_search_runs(
    monkeypatch: pytest.MonkeyPatch,
    edges: list[tuple[int, int, float]],
    seeds: dict[int, float],
    cap: float,
) -> None:
    """No methodology has a negative or NaN cap, nor a network a NaN offset (an
    infinite one, an illegal approach, is dropped before); the scipy search
    answers them as it always did."""
    monkeypatch.setattr(leg_cap_kernel, "leg_capped_min_chunk", _refuse)
    graph = _graph(3, edges, directed=False)

    got = core._leg_capped_distances(graph, seeds, 3, cap)

    want = core._leg_capped_distances_scipy(graph, seeds, 3, cap)
    assert np.array_equal(got, want, equal_nan=True)


def test_a_street_of_negative_length_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kernel would loop or overrun its heap on one, and scipy's search hangs
    or aborts the process; no network has one."""
    monkeypatch.setattr(leg_cap_kernel, "leg_capped_min_chunk", _refuse)
    monkeypatch.setattr(core, "_leg_capped_distances_scipy", _refuse)
    graph = _graph(3, [(0, 1, 10.0), (1, 2, -1.0)], directed=False)

    with pytest.raises(ValueError, match="negative length"):
        core._leg_capped_distances(graph, {0: 0.0}, 3, 500.0)


# ---- cooperative cancellation ----------------------------------------------


def _counting_chunks(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Counts kernel calls, each slowed so the abort lands while chunks are
    still queued."""
    calls: list[int] = []
    real = leg_cap_kernel.leg_capped_min_chunk

    def counting(*args: Any) -> None:
        calls.append(1)
        time.sleep(0.01)
        real(*args)

    monkeypatch.setattr(leg_cap_kernel, "leg_capped_min_chunk", counting)
    monkeypatch.setattr(core, "_REACH_CHUNK_SOURCES", 7)
    return calls


def test_cancellation_lands_between_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _counting_chunks(monkeypatch)
    graph = _grid(20)
    probes = iter([False, True])

    with bind_abort_check(lambda: next(probes)):
        with pytest.raises(IndicatorAbortedError):
            core._leg_capped_distances(
                graph, _seeds(graph, 200), graph.num_nodes(), 500.0, max_workers=1
            )

    assert len(calls) == 1


def test_cancellation_drops_queued_chunks_and_releases_the_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _counting_chunks(monkeypatch)
    graph = _grid(20)

    with bind_abort_check(lambda: True):
        with pytest.raises(IndicatorAbortedError):
            core._leg_capped_distances(
                graph, _seeds(graph, 200), graph.num_nodes(), 500.0, max_workers=4
            )

    assert len(calls) < 200 // 7, "queued chunks ran after the abort"
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and any(
        t.name.startswith("leg-cap-search") for t in threading.enumerate()
    ):
        time.sleep(0.05)
    assert not any(t.name.startswith("leg-cap-search") for t in threading.enumerate())
