"""The DuckDB adapter hands the legacy fold's engine the selected ways as arrays."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import osmium
import pytest

from ghsci.storage.duckdb.osm_network import (
    DuckDbOsmPbfNetworkReader,
    OsmPbfNetworkReadError,
)
from ghsci.storage.interfaces.osm_network import (
    OsmNetworkReadSpec,
    OsmTagExclusion,
    RawWayTables,
)

pytestmark = pytest.mark.unit

Node = tuple[int, float, float]
Way = tuple[int, list[int], dict[str, str]]

_BOUNDS = (0.0, 0.0, 0.5, 0.5)


def _write(path: Path, nodes: list[Node], ways: list[Way]) -> None:
    with osmium.SimpleWriter(str(path), overwrite=True) as writer:
        for node_id, lon, lat in nodes:
            writer.add_node(osmium.osm.mutable.Node(id=node_id, location=(lon, lat)))
        for way_id, refs, tags in ways:
            writer.add_way(osmium.osm.mutable.Way(id=way_id, nodes=refs, tags=tags))


def _spec(required: tuple[str, ...] = ("highway",)) -> OsmNetworkReadSpec:
    return OsmNetworkReadSpec(
        required_tags=required,
        exclusions=(OsmTagExclusion(key="access", pattern="private"),),
        bidirectional=False,
    )


def _read(tmp_path: Path, pbf: Path, **kwargs: object) -> RawWayTables:
    reader = DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill")
    return reader.read_ways(
        pbf_path=pbf,
        bounds=kwargs.pop("bounds", _BOUNDS),  # type: ignore[arg-type]
        spec=kwargs.pop("spec", _spec()),  # type: ignore[arg-type]
    )


_NODES: list[Node] = [
    (1, 0.1, 0.1),
    (2, 0.2, 0.1),
    (3, 0.3, 0.1),
    (4, 0.45, 0.45),
    (5, 0.9, 0.9),  # outside the bounds, on a way that has a node inside
    (6, 0.8, 0.8),  # on a way with no node inside
    (7, 0.85, 0.85),
]
_WAYS: list[Way] = [
    (30, [4, 5], {"highway": "service", "oneway": "-1"}),
    (10, [1, 1, 2, 3], {"highway": "residential"}),
    (20, [3, 4], {"highway": "residential", "oneway": "yes"}),
    (40, [1, 2], {"highway": "service", "access": "private"}),  # profile excludes it
    (50, [6, 7], {"highway": "residential"}),  # no node inside the bounds
    (60, [2, 3], {"highway": "residential", "junction": "roundabout"}),
    (70, [3, 2], {"highway": "footway", "oneway": "no"}),
    (80, [1, 3], {"building": "yes"}),  # not a highway
]


def test_the_selected_ways_come_back_in_id_order_as_flat_arrays(tmp_path: Path) -> None:
    pbf = tmp_path / "ways.osm.pbf"
    _write(pbf, _NODES, _WAYS)

    tables = _read(tmp_path, pbf)

    assert tables.way_id.tolist() == [10, 20, 30, 60, 70]
    assert tables.way_oneway.tolist() == [False, True, True, True, False]
    assert tables.way_reversed.tolist() == [False, False, True, False, False]
    assert tables.highway_values == ("footway", "residential", "service")
    assert [tables.highway_values[c] for c in tables.way_highway] == [
        "residential",
        "residential",
        "service",
        "residential",
        "footway",
    ]
    # the references are kept as the file has them, repeats included: the arcs drop them
    assert tables.ref_way.tolist() == [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4]
    assert tables.ref_node.tolist() == [1, 1, 2, 3, 3, 4, 4, 5, 2, 3, 3, 2]
    # every node a selected way references, wherever it lies; none of the others
    assert tables.node_id.tolist() == [1, 2, 3, 4, 5]
    assert tables.lon.tolist() == [0.1, 0.2, 0.3, 0.45, 0.9]
    assert tables.stats.selected_ways == 5
    assert tables.stats.selected_nodes == 5


def test_the_types_are_the_ones_the_engine_indexes_with(tmp_path: Path) -> None:
    pbf = tmp_path / "ways.osm.pbf"
    _write(pbf, _NODES, _WAYS)
    tables = _read(tmp_path, pbf)
    assert tables.node_id.dtype == np.int64
    assert tables.lon.dtype == tables.lat.dtype == np.float64
    assert tables.way_oneway.dtype == tables.way_reversed.dtype == np.bool_
    assert tables.way_highway.dtype == np.int32
    assert tables.ref_way.dtype == np.int32
    assert tables.ref_node.dtype == np.int64


def test_coordinates_are_rounded_to_the_seven_decimals_of_osm(tmp_path: Path) -> None:
    pbf = tmp_path / "ways.osm.pbf"
    _write(
        pbf, [(1, 0.12345678, 0.1), (2, 0.2, 0.1)], [(1, [1, 2], {"highway": "path"})]
    )
    assert _read(tmp_path, pbf).lon.tolist() == [0.1234568, 0.2]


def test_the_order_of_the_elements_in_the_file_does_not_matter(tmp_path: Path) -> None:
    ordered, shuffled = tmp_path / "a.osm.pbf", tmp_path / "b.osm.pbf"
    _write(ordered, _NODES, _WAYS)
    _write(shuffled, list(reversed(_NODES)), list(reversed(_WAYS)))

    a, b = _read(tmp_path, ordered), _read(tmp_path, shuffled)

    for name in (
        "node_id",
        "lon",
        "lat",
        "way_id",
        "way_oneway",
        "way_reversed",
        "way_highway",
        "ref_way",
        "ref_node",
    ):
        assert np.array_equal(getattr(a, name), getattr(b, name)), name
    assert a.highway_values == b.highway_values


def test_a_repeated_way_id_is_refused_like_the_xml_path_refuses_it(
    tmp_path: Path,
) -> None:
    pbf = tmp_path / "twice.osm.pbf"
    _write(
        pbf,
        _NODES,
        [(10, [1, 2], {"highway": "path"}), (10, [2, 3], {"highway": "path"})],
    )
    with pytest.raises(OsmPbfNetworkReadError) as caught:
        _read(tmp_path, pbf)
    assert caught.value.error_code == "osm_pbf_unsorted"


def test_a_repeated_node_id_is_refused(tmp_path: Path) -> None:
    pbf = tmp_path / "twice.osm.pbf"
    _write(pbf, [*_NODES, (2, 0.2, 0.1)], [(10, [1, 2], {"highway": "path"})])
    with pytest.raises(OsmPbfNetworkReadError) as caught:
        _read(tmp_path, pbf)
    assert caught.value.error_code == "osm_pbf_unsorted"


def test_a_way_with_a_node_the_file_lacks_is_refused(tmp_path: Path) -> None:
    pbf = tmp_path / "clipped.osm.pbf"
    _write(pbf, _NODES[:2], [(10, [1, 2, 99], {"highway": "path"})])
    with pytest.raises(OsmPbfNetworkReadError) as caught:
        _read(tmp_path, pbf)
    assert caught.value.error_code == "osm_incomplete_way_references"


def test_an_area_with_no_node_or_no_matching_way_is_filter_empty(
    tmp_path: Path,
) -> None:
    pbf = tmp_path / "ways.osm.pbf"
    _write(pbf, _NODES, _WAYS)
    for bounds in (
        (0.6, 0.0, 0.7, 0.1),
        (0.0, 0.0, 0.15, 0.15),
    ):  # no node; nodes, no matching way inside
        if bounds[2] == 0.15:
            only_private = tmp_path / "private.osm.pbf"
            _write(
                only_private,
                _NODES,
                [(40, [1, 2], {"highway": "service", "access": "private"})],
            )
            target = only_private
        else:
            target = pbf
        with pytest.raises(OsmPbfNetworkReadError) as caught:
            _read(tmp_path, target, bounds=bounds)
        assert caught.value.error_code == "osm_network_filter_empty"


def test_a_profile_that_does_not_require_highway_is_refused(tmp_path: Path) -> None:
    pbf = tmp_path / "ways.osm.pbf"
    _write(pbf, _NODES, _WAYS)
    with pytest.raises(OsmPbfNetworkReadError) as caught:
        _read(tmp_path, pbf, spec=_spec(required=("name",)))
    assert caught.value.error_code == "osm_network_profile_invalid"


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(OsmPbfNetworkReadError) as caught:
        _read(tmp_path, tmp_path / "nothing.osm.pbf")
    assert caught.value.error_code == "osm_prepared_artifact_missing"
