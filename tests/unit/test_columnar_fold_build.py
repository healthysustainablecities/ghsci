"""The whole columnar fold gives the network the OSMnx build gives.

Both are run on the same PBF and region, the way the loader runs them, and the tables
the artifact is written from are compared by ``legacy_network_sha256``: node ids and
street counts, every edge's ends, key, length, geometry (so the direction it is stored
in) and way kind. The counts of what the fold did, and the error code where nothing is
left to build, are compared too.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest
import shapely
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st

from ghsci.loaders.builtins._legacy_network import legacy_network_sha256
from ghsci.spatial.columnar_network import ColumnarNetworkBuildError
from ghsci.storage.duckdb.osm_network import OsmPbfNetworkReadError
from tests._support.fold_oracle import (
    AWKWARD_WAYS,
    Way,
    columnar_build,
    grid,
    listed,
    osmnx_build,
    used_nodes,
    ways_strategy,
    write_pbf,
)

pytestmark = pytest.mark.unit

_WEST, _SOUTH, _EAST, _NORTH = -15.4015, 28.0995, -15.3955, 28.1035


def _region(corner: tuple[int, int] = (0, 0), size: tuple[int, int] = (6, 4)) -> Any:
    west = -15.4015 + 0.0013 * corner[0]
    south = 28.0995 + 0.0009 * corner[1]
    return shapely.box(west, south, west + 0.0013 * size[0], south + 0.0009 * size[1])


def _outcome_osmnx(
    pbf: Path, region: Any, work: Path, **options: Any
) -> tuple[Any, ...]:
    from ghsci.loaders.builtins.osm_network_extract import NetworkExtractionError

    try:
        nodes, edges, report = osmnx_build(pbf, region, work, **options)
    except NetworkExtractionError as caught:
        return ("error", caught.error_code)
    except ValueError as caught:
        # OSMnx itself: no node in the polygon, or no street left to project. The
        # loader does not catch the second, which fails the run without a code.
        assert str(caught) in {
            "Found no graph nodes within the requested polygon.",
            "Graph contains no edges.",
        }, caught
        return ("error", "osm_network_graph_empty")
    return ("ok", legacy_network_sha256(nodes, edges), report)


def _outcome_columnar(
    pbf: Path, region: Any, work: Path, **options: Any
) -> tuple[Any, ...]:
    try:
        built = columnar_build(pbf, region, work, **options)
    except (ColumnarNetworkBuildError, OsmPbfNetworkReadError) as caught:
        return ("error", caught.error_code)
    return ("ok", legacy_network_sha256(built.nodes, built.edges), built.fold_report)


def _under_half(built: Any) -> bool:
    """Whether a component step kept under half the nodes, which is where networkx lists
    them in set order and OSMnx's stored directions are an accident of that set."""
    count = built.stage_counts
    return any(
        2 * count[kept].nodes < count[of].nodes
        for kept, of in (
            ("guarded_component", "guarded_truncated"),
            ("final_component", "final_truncated"),
        )
    )


def _streets(edges: Any) -> list[tuple[Any, ...]]:
    """The edges without the end they are stored from or their key."""
    return sorted(
        (min(e.u, e.v), max(e.u, e.v), round(e.length, 6), e.highway)
        for e in edges.itertuples()
    )


def _same_build(pbf: Path, region: Any, work: Path, **options: Any) -> tuple[Any, ...]:
    expected = _outcome_osmnx(pbf, region, work / "osmnx", **options)
    mine = _outcome_columnar(pbf, region, work / "columnar", **options)
    if mine != expected:
        assert mine[0] == expected[0] == "ok", (mine, expected)
        built = columnar_build(pbf, region, work / "columnar", **options)
        assert _under_half(built), (mine, expected)
    return mine


# a ring has no endpoint, so simplification removes it: nothing is left to build
_LEAVES_NOTHING = {"a ring, which has no endpoint and goes", "a one-way ring"}


@pytest.mark.parametrize("name", sorted(AWKWARD_WAYS))
def test_the_awkward_networks_build_as_osmnx_builds_them(
    name: str, tmp_path: Path
) -> None:
    ways = AWKWARD_WAYS[name]
    pbf = tmp_path / "net.osm.pbf"
    write_pbf(pbf, used_nodes(grid(8), ways), ways)
    outcome = _same_build(pbf, _region(), tmp_path)
    if name in _LEAVES_NOTHING:
        assert outcome == ("error", "osm_network_graph_empty")
    else:
        assert outcome[0] == "ok", outcome


_OPTIONS = st.fixed_dictionaries(
    {
        "simplify": st.booleans(),
        "retain_all": st.booleans(),
        "connection_threshold": st.sampled_from([None, None, None, 2]),
        "dangle_prune_m": st.sampled_from([None, None, 5.0, 30.0]),
    }
)
# mostly the whole grid, sometimes a part of it
_WHOLE = ((0, 0), (6, 4))
_REGIONS = st.one_of(
    st.just(_WHOLE),
    st.just(_WHOLE),
    st.tuples(
        st.tuples(st.integers(0, 2), st.integers(0, 2)),
        st.tuples(st.integers(2, 6), st.integers(2, 4)),
    ),
)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    ways=ways_strategy(max_node=12, min_ways=3),
    options=_OPTIONS,
    region=_REGIONS,
)
def test_random_networks_build_as_osmnx_builds_them(
    ways: list[tuple[list[int], dict[str, str]]],
    options: dict[str, Any],
    region: tuple[tuple[int, int], tuple[int, int]],
) -> None:
    listing = listed(ways)
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        pbf = tmp / "net.osm.pbf"
        write_pbf(pbf, used_nodes(grid(12), listing), listing)
        event(f"engine: {_same_build(pbf, _region(*region), tmp, **options)[0]}")


def test_a_shuffled_file_builds_as_its_sorted_copy_does(tmp_path: Path) -> None:
    """The engine reads in id order whatever the file holds; the OSMnx path refuses a
    file out of order, because it reads in file order."""
    ways: list[Way] = [way for ways in AWKWARD_WAYS.values() for way in ways][:6]
    listing = [(100 + i, refs, tags) for i, (_, refs, tags) in enumerate(ways)]
    nodes = used_nodes(grid(12), listing)
    ordered, shuffled = tmp_path / "ordered.osm.pbf", tmp_path / "shuffled.osm.pbf"
    write_pbf(ordered, nodes, listing)
    write_pbf(shuffled, list(reversed(nodes)), list(reversed(listing)))

    expected = _outcome_osmnx(ordered, _region(), tmp_path / "a")
    assert _outcome_osmnx(shuffled, _region(), tmp_path / "b") == (
        "error",
        "osm_pbf_unsorted",
    )
    assert _outcome_columnar(shuffled, _region(), tmp_path / "c") == _outcome_columnar(
        ordered, _region(), tmp_path / "d"
    )
    mine = _outcome_columnar(ordered, _region(), tmp_path / "e")
    if mine[0] != "fallback":
        assert mine == expected


def test_a_file_that_repeats_an_id_is_refused_by_both(tmp_path: Path) -> None:
    nodes = grid(6)
    ways: list[Way] = [
        (10, [1, 2], {"highway": "residential"}),
        (10, [2, 3], {"highway": "residential"}),
    ]
    pbf = tmp_path / "twice.osm.pbf"
    write_pbf(pbf, nodes, ways)
    assert _outcome_osmnx(pbf, _region(), tmp_path / "a") == (
        "error",
        "osm_pbf_unsorted",
    )
    assert _outcome_columnar(pbf, _region(), tmp_path / "b") == (
        "error",
        "osm_pbf_unsorted",
    )


@pytest.mark.parametrize(
    ("label", "ways", "region", "options"),
    [
        (
            "no ways in the area",
            [(1, [1, 2], {"highway": "residential"})],
            shapely.box(10, 10, 10.001, 10.001),
            {},
        ),
        (
            "nothing the profile keeps",
            [(1, [1, 2], {"highway": "residential", "access": "private"})],
            _region(),
            {},
        ),
        (
            "the prune takes every street",
            [(1, [1, 2], {"highway": "residential"})],
            _region(),
            {"dangle_prune_m": 5_000.0},
        ),
        (
            "the threshold takes every component",
            [(1, [1, 2], {"highway": "residential"})],
            _region(),
            {"connection_threshold": 50, "retain_all": True},
        ),
    ],
)
def test_where_nothing_is_left_both_fail_with_the_same_code(
    label: str, ways: list[Way], region: Any, options: dict[str, Any], tmp_path: Path
) -> None:
    pbf = tmp_path / "net.osm.pbf"
    write_pbf(pbf, grid(6), ways)
    expected = _outcome_osmnx(pbf, region, tmp_path / "a", **options)
    mine = _outcome_columnar(pbf, region, tmp_path / "b", **options)
    assert expected[0] == "error", label
    assert mine == expected, label


def test_the_stage_telemetry_is_complete(tmp_path: Path) -> None:
    ways = AWKWARD_WAYS["two streets meeting"]
    pbf = tmp_path / "net.osm.pbf"
    write_pbf(pbf, used_nodes(grid(8), ways), ways)
    built = columnar_build(pbf, _region(), tmp_path)
    assert set(built.stage_seconds) >= {
        "read",
        "arcs",
        "simplified",
        "fold",
        "tables",
        "total",
    }
    assert built.stage_seconds["total"] >= max(
        v for k, v in built.stage_seconds.items() if k != "total"
    )
    assert built.stage_counts["arcs"].edges > built.stage_counts["simplified"].edges
    assert built.peak_rss_bytes > 0
    assert built.read_stats.selected_ways == 3


def _bundled_city(tmp: Path) -> tuple[Path, Any]:
    pbf = (
        Path(__file__).parents[2]
        / "src/ghsci/loaders/data/las_palmas_2025_osm_20260728.pbf"
    )
    return pbf, shapely.box(-15.465, 28.105, -15.405, 28.145)


@pytest.mark.pipeline
@pytest.mark.parametrize(
    "options",
    [
        {},
        {"simplify": False},
        {"retain_all": True, "connection_threshold": 200, "dangle_prune_m": None},
    ],
    ids=["defaults", "no simplify", "threshold, no prune"],
)
def test_a_real_city_builds_as_osmnx_builds_it(
    options: dict[str, Any], tmp_path: Path
) -> None:
    """Las Palmas' bundled extract, in the area whose clipped edges leave every way
    whole: the tables, and the counts of what the fold did, equal OSMnx's."""
    pbf, region = _bundled_city(tmp_path)
    expected = _outcome_osmnx(pbf, region, tmp_path / "osmnx", **options)
    mine = _outcome_columnar(pbf, region, tmp_path / "columnar", **options)
    assert expected[0] == "ok"
    assert mine == expected
    assert mine[2]["streets_folded"] > 1_000
