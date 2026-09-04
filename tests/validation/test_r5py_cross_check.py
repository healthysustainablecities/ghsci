"""Tier 3 — the engine against a third-party routing engine (R5, via r5py).

The other tiers check GHSCI against arithmetic and against an independent
shortest-path implementation fed GHSCI's own network. Both share this
codebase's idea of what the network IS. R5 does not: it reads the same
``.osm.pbf`` with its own parser, its own tag permissions and its own
geometry, and routes with its own algorithm. That is the point — it is the
only check here that could catch a systematic error in how GHSCI turns OSM
into a routable graph.

It is also why the tolerance is loose and declared rather than tight. Known
reasons the two disagree even when both are right:

* **Different ways are walkable.** GHSCI applies the published pedestrian
  profile; R5 applies its own traversal permissions. A path one includes and
  the other excludes changes the route, not just the number.
* **Different snapping.** Each engine attaches an endpoint to its own network
  in its own way, so a few metres of difference is structural.
* **Different geometry.** R5 splits and simplifies edges its own way; lengths
  along the "same" street need not agree exactly.
* **Distance vs. time.** R5 is a travel-time engine; the itinerary distance
  used here is the geometric length of the route it chose, which is the
  comparable quantity. GHSCI has no travel-time model at all (see the
  limitations section of the accessibility pipeline doc).

**Walking only, deliberately.** R5 cannot serve as a distance oracle for the
directed modes: its bicycle router optimises level-of-traffic-stress comfort
and its car router works in per-link travel time, so both routinely choose a
different route than the shortest legal one. Measured on this AOI, cycling
disagrees by a median of 29% with r=0.75 — the engines are answering different
questions, and no tolerance makes that comparison meaningful. Directedness is
validated instead by inequalities that must hold whatever the right answer is
(``test_directed_invariants.py``).

So this asserts what a cross-check can honestly assert: that the two agree on
the SHAPE of the answer — same order of magnitude, tightly correlated, no
systematic bias — and it reports the distribution when it does not.
"""

from __future__ import annotations

import math
import statistics
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.validation.conftest import AOI

pytestmark = pytest.mark.validation

#: How far apart the sampled origin/destination pairs are, in metres. Short
#: enough to stay inside the AOI, long enough that snapping differences are a
#: small fraction of the answer.
_MIN_PAIR_M = 250.0
_MAX_PAIR_M = 900.0
_PAIRS = 12

#: Declared tolerances. The median is the headline: half the routes must agree
#: closely, which a systematic error (a wrong metric, an ignored restriction,
#: a factor) cannot survive. Individual routes are allowed to diverge widely
#: because a single differing way can legitimately reroute one of them.
#: Set against what the engines actually do, not against what would be easy
#: to pass: measured on Florence, the median route differs by 0.1% and the
#: worst by 2.0%, with r=1.000 over twelve routes. A 25% tolerance would have
#: rubber-stamped a doubled metric. The margin here absorbs a different city
#: and a different extract without absorbing a method error.
_MAX_MEDIAN_RELATIVE_DIFFERENCE = 0.05
_MAX_ROUTES_DIVERGING = 0.20
_ROUTE_DIVERGENCE = 0.15


@pytest.fixture(scope="session")
def ghsci_network(clipped_pbf: Path, tmp_path_factory: pytest.TempPathFactory):
    """The clipped AOI through GHSCI's own production network build."""
    import shapely.geometry as sg

    from ghsci.loaders.builtins.network_profiles import resolve_profile
    from ghsci.spatial.columnar_network import (
        ColumnarNetworkOptions,
        build_columnar_network,
    )
    from ghsci.storage.duckdb.osm_network import DuckDbOsmPbfNetworkReader
    from ghsci.storage.interfaces.osm_network import OsmNetworkReadSpec

    profile = resolve_profile("ghsci_pedestrian")
    polygon = sg.box(*AOI)
    result = build_columnar_network(
        reader=DuckDbOsmPbfNetworkReader(
            temp_parent=tmp_path_factory.mktemp("r5-network")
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


def _ghsci_distances(network, pairs: list[tuple[int, int]]) -> list[float | None]:
    """Network distance for each (origin osmid, destination osmid) pair."""
    from ghsci.indicators.builtins._accessibility_core import (
        _bounded_dijkstra_distances,
        _build_rx_network_tables,
    )

    graph, _kdtree, nid_to_idx = _build_rx_network_tables(network)
    out: list[float | None] = []
    for origin, destination in pairs:
        distances = _bounded_dijkstra_distances(
            graph, [nid_to_idx[origin]], _MAX_PAIR_M * 4
        )
        out.append(distances.get(nid_to_idx[destination]))
    return out


def _sample_pairs(
    network,
) -> list[tuple[int, int, tuple[float, float], tuple[float, float]]]:
    """Well-separated node pairs, deterministic in the network's own order."""
    import shapely.geometry as sg

    from ghsci.spatial.geo import reproject

    nodes = [
        (int(row.osmid), float(row.x), float(row.y))
        for row in network.nodes.itertuples(index=False)
    ]
    chosen: list[tuple[int, int, tuple[float, float], tuple[float, float]]] = []
    stride = max(1, len(nodes) // (_PAIRS * 8))
    sampled = nodes[::stride]
    for i, (osmid_a, xa, ya) in enumerate(sampled):
        for osmid_b, xb, yb in sampled[i + 1 :]:
            separation = math.dist((xa, ya), (xb, yb))
            if _MIN_PAIR_M <= separation <= _MAX_PAIR_M:
                as_wgs84 = [
                    reproject(sg.Point(x, y), src_crs="EPSG:3857", dst_crs="EPSG:4326")
                    for x, y in ((xa, ya), (xb, yb))
                ]
                chosen.append(
                    (
                        osmid_a,
                        osmid_b,
                        (as_wgs84[0].x, as_wgs84[0].y),
                        (as_wgs84[1].x, as_wgs84[1].y),
                    )
                )
                break
        if len(chosen) >= _PAIRS:
            break
    return chosen


def _r5_distances(
    pbf: Path, pairs: list[tuple[int, int, tuple[float, float], tuple[float, float]]]
) -> list[float | None]:
    import geopandas as gpd
    import r5py
    import shapely.geometry as sg

    network = r5py.TransportNetwork(osm_pbf=str(pbf))
    origins = gpd.GeoDataFrame(
        {"id": [f"o{i}" for i in range(len(pairs))]},
        geometry=[sg.Point(*pair[2]) for pair in pairs],
        crs="EPSG:4326",
    )
    destinations = gpd.GeoDataFrame(
        {"id": [f"d{i}" for i in range(len(pairs))]},
        geometry=[sg.Point(*pair[3]) for pair in pairs],
        crs="EPSG:4326",
    )
    itineraries = r5py.DetailedItineraries(
        network,
        origins=origins,
        destinations=destinations,
        transport_modes=[r5py.TransportMode.WALK],
        snap_to_network=True,
        force_all_to_all=False,
    )
    if "distance" not in itineraries.columns:  # pragma: no cover - API drift
        pytest.skip(f"r5py returned no distance column: {list(itineraries.columns)}")
    # One row per leg; a walking itinerary is one leg, but sum defensively.
    totals = itineraries.groupby(["from_id", "to_id"])["distance"].sum()
    out: list[float | None] = []
    for i in range(len(pairs)):
        key = (f"o{i}", f"d{i}")
        value = totals.get(key)
        out.append(float(value) if value is not None and value == value else None)
    return out


def test_walking_distances_agree_with_r5(
    r5py_environment: str, clipped_pbf: Path, ghsci_network
) -> None:
    pairs = _sample_pairs(ghsci_network)
    if len(pairs) < 4:
        pytest.skip(f"only {len(pairs)} usable node pairs in the AOI")

    ours = _ghsci_distances(ghsci_network, [(a, b) for a, b, _o, _d in pairs])
    theirs = _r5_distances(clipped_pbf, pairs)

    routed_by_r5 = [other for other in theirs if other is not None and other > 0]
    if len(routed_by_r5) < 4:
        pytest.skip(f"R5 routed only {len(routed_by_r5)} of {len(pairs)} pairs")

    comparable = [
        (mine, other)
        for mine, other in zip(ours, theirs, strict=True)
        if mine is not None and other is not None and other > 0
    ]
    # A skip here would hide the very failure this tier exists to catch: if R5
    # routed these pairs and GHSCI did not, the engine under test is broken,
    # not the environment.
    assert len(comparable) >= 4, (
        f"R5 routed {len(routed_by_r5)} pairs but GHSCI routed only "
        f"{sum(1 for value in ours if value is not None)} — the engine failed "
        f"to find journeys a third-party engine finds on the same network"
    )

    relative = [abs(mine - other) / other for mine, other in comparable]
    median = statistics.median(relative)
    diverging = sum(1 for value in relative if value > _ROUTE_DIVERGENCE)
    report = "; ".join(
        f"{mine:.0f}m vs {other:.0f}m ({rel:+.0%})"
        for (mine, other), rel in zip(comparable, relative, strict=True)
    )

    assert median <= _MAX_MEDIAN_RELATIVE_DIFFERENCE, (
        f"GHSCI and R5 disagree systematically on walking distance: median "
        f"relative difference {median:.0%} over {len(comparable)} routes "
        f"(tolerance {_MAX_MEDIAN_RELATIVE_DIFFERENCE:.0%}). A systematic gap "
        f"is a method difference, not snapping noise. Routes: {report}"
    )
    assert diverging <= math.ceil(_MAX_ROUTES_DIVERGING * len(comparable)), (
        f"{diverging} of {len(comparable)} routes differ by more than "
        f"{_ROUTE_DIVERGENCE:.0%}. A handful is expected (one differing way "
        f"reroutes a whole trip); this many suggests the networks disagree. "
        f"Routes: {report}"
    )


def test_the_two_engines_rank_routes_the_same_way(
    r5py_environment: str, clipped_pbf: Path, ghsci_network
) -> None:
    """Correlation catches what the median cannot: a constant offset can pass
    a tolerance while the engines still disagree about which trips are long."""
    pairs = _sample_pairs(ghsci_network)
    ours = _ghsci_distances(ghsci_network, [(a, b) for a, b, _o, _d in pairs])
    theirs = _r5_distances(clipped_pbf, pairs)
    routed_by_r5 = [other for other in theirs if other is not None and other > 0]
    if len(routed_by_r5) < 5:
        pytest.skip(f"R5 routed only {len(routed_by_r5)} pairs")
    comparable = [
        (mine, other)
        for mine, other in zip(ours, theirs, strict=True)
        if mine is not None and other is not None and other > 0
    ]
    # Assert rather than skip, for the same reason as the test above: an
    # engine that finds nothing must fail this tier, not opt out of it.
    assert len(comparable) >= 5, (
        f"R5 routed {len(routed_by_r5)} pairs but only {len(comparable)} were "
        f"comparable — the engine under test failed to route them"
    )

    mine = [a for a, _ in comparable]
    other = [b for _, b in comparable]
    correlation = statistics.correlation(mine, other)
    assert correlation >= 0.9, (
        f"GHSCI and R5 rank these {len(comparable)} routes differently "
        f"(r={correlation:.2f}): the engines disagree about which journeys are "
        f"long, which no amount of snapping noise explains."
    )
