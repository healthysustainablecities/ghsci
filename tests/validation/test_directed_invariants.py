"""Tier 1b — directedness on REAL data, checked by inequalities.

The third-party tier cannot certify the directed engine. R5's bicycle router
optimises a comfort cost (level of traffic stress), and its car router works in
per-link travel time; neither answers "what is the shortest legal distance",
so disagreement with it is not evidence of an error. Measured on a real
Florence extract, GHSCI and R5 differ by a median of 29% on cycling routes
with r=0.75 — the two engines are answering different questions, and no
tolerance would make that comparison meaningful.

What CAN be checked on real data, without any external engine, are properties
that must hold whatever the right answer is:

* **Restrictions never help.** Forbidding movements cannot shorten a journey,
  so every directed distance is greater than or equal to the undirected
  distance over the same network. A sign error in the transpose, or seeding
  the wrong endpoint of a one-way, breaks this immediately.
* **Restrictions actually bite.** On a network with one-way streets some pairs
  must be ASYMMETRIC: A→B and B→A cannot all be equal, or direction is being
  ignored — the original defect.
* **Symmetry is exact where it should be.** The pedestrian graph must be
  perfectly symmetric, which is what makes the asymmetry above meaningful.
"""

from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.validation.conftest import AOI

pytestmark = pytest.mark.validation


@pytest.fixture(scope="session")
def directed_network(clipped_pbf: Path, tmp_path_factory: pytest.TempPathFactory):
    """The clipped AOI built through the CYCLING profile (one-ways preserved)."""
    import shapely.geometry as sg

    from ghsci.loaders.builtins.network_profiles import resolve_profile
    from ghsci.spatial.columnar_network import (
        ColumnarNetworkOptions,
        build_columnar_network,
    )
    from ghsci.storage.duckdb.osm_network import DuckDbOsmPbfNetworkReader
    from ghsci.storage.interfaces.osm_network import OsmNetworkReadSpec

    profile = resolve_profile("cycling")
    assert not profile.bidirectional, "the cycling profile must be directed"
    polygon = sg.box(*AOI)
    result = build_columnar_network(
        reader=DuckDbOsmPbfNetworkReader(
            temp_parent=tmp_path_factory.mktemp("directed-network")
        ),
        pbf_path=clipped_pbf,
        region_polygon=polygon,
        guarded_polygon=polygon,
        read_spec=OsmNetworkReadSpec(
            required_tags=profile.required_tags,
            exclusions=profile.exclusions,
            bidirectional=profile.bidirectional,
        ),
        target_crs="EPSG:3857",
        options=ColumnarNetworkOptions(simplify=True, retain_all=False),
    )
    return SimpleNamespace(nodes=result.nodes, edges=result.edges)


def _sample_nodes(network, count: int = 40) -> list[int]:
    ids = [int(row.osmid) for row in network.nodes.itertuples(index=False)]
    stride = max(1, len(ids) // count)
    return ids[::stride][:count]


def _distance_matrix(
    network, *, bidirectional: bool, sources: list[int], cutoff: float
):
    from ghsci.indicators.builtins._accessibility_core import (
        _bounded_dijkstra_distances,
        _build_rx_network_tables,
    )

    graph, _kdtree, nid_to_idx = _build_rx_network_tables(
        network, bidirectional=bidirectional
    )
    out: dict[tuple[int, int], float] = {}
    for source in sources:
        distances = _bounded_dijkstra_distances(graph, [nid_to_idx[source]], cutoff)
        for target in sources:
            value = distances.get(nid_to_idx[target])
            if value is not None:
                out[(source, target)] = value
    return out


def test_the_network_actually_contains_one_way_streets(directed_network) -> None:
    """Otherwise every assertion below is vacuous."""
    from ghsci.indicators.builtins._accessibility_core import _build_rx_network_tables

    graph, _kdtree, _nid = _build_rx_network_tables(
        directed_network, bidirectional=False
    )
    arcs = graph.weighted_edge_list()
    one_way = sum(1 for u, v, _w in arcs if not graph.has_edge(v, u))
    assert one_way > 0, "no one-way arcs in the AOI: pick an AOI that has some"
    assert one_way < len(arcs), "every arc is one-way, which is not a real city"


def test_restrictions_never_shorten_a_journey(directed_network) -> None:
    """dist_directed(A→B) >= dist_undirected(A→B), always. Forbidding moves
    cannot create a shortcut — so a directed distance BELOW the undirected one
    means the search took an illegal edge."""
    sources = _sample_nodes(directed_network)
    cutoff = 3000.0
    directed = _distance_matrix(
        directed_network, bidirectional=False, sources=sources, cutoff=cutoff
    )
    undirected = _distance_matrix(
        directed_network, bidirectional=True, sources=sources, cutoff=cutoff
    )
    assert directed, "no directed distances computed"

    violations = [
        (pair, value, undirected[pair])
        for pair, value in directed.items()
        if pair in undirected and value < undirected[pair] - 1e-6
    ]
    assert not violations, (
        f"{len(violations)} directed distances are SHORTER than the same "
        f"journey on the unrestricted network, which is impossible: "
        f"{violations[:3]}"
    )


def test_one_way_streets_make_some_journeys_asymmetric(directed_network) -> None:
    """The defect this engine exists to fix: with direction discarded, A→B and
    B→A were always equal. On a real network with one-ways they must not be."""
    sources = _sample_nodes(directed_network)
    directed = _distance_matrix(
        directed_network, bidirectional=False, sources=sources, cutoff=3000.0
    )
    asymmetric = [
        (a, b, directed[(a, b)], directed[(b, a)])
        for (a, b) in directed
        if a < b
        and (b, a) in directed
        and not math.isclose(directed[(a, b)], directed[(b, a)], rel_tol=1e-9)
    ]
    assert asymmetric, (
        "every sampled journey is symmetric on a network that contains one-way "
        "streets — direction is being ignored somewhere"
    )


def test_the_pedestrian_network_is_exactly_symmetric(directed_network) -> None:
    """The control. A walk is symmetric by construction, so any asymmetry here
    would mean the asymmetry found above came from the plumbing, not from
    one-way streets."""
    sources = _sample_nodes(directed_network)
    undirected = _distance_matrix(
        directed_network, bidirectional=True, sources=sources, cutoff=3000.0
    )
    for (a, b), value in undirected.items():
        reverse = undirected.get((b, a))
        if reverse is not None:
            assert math.isclose(value, reverse, rel_tol=1e-9), (a, b, value, reverse)
