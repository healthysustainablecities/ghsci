"""Reference-complete PBF extraction and canonical OSMnx parity gates."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import osmium
import pytest

from ghsci.loaders.builtins.network_profiles import NETWORK_PROFILES
from ghsci.loaders.builtins.osm_network_extract import (
    NetworkExtractionError,
    extract_network_xml,
    read_pbf_metadata,
    validate_pbf_coverage,
)


def _write_pbf(
    path: Path,
    *,
    nodes: list[tuple[int, float, float]],
    ways: list[tuple[int, list[int], dict[str, str]]],
) -> None:
    header = osmium.io.Header()
    header.add_box(
        osmium.osm.Box(osmium.osm.Location(0.0, 0.0), osmium.osm.Location(1.0, 1.0))
    )
    header.set("osmosis_replication_timestamp", "2026-01-01T00:00:00Z")
    with osmium.SimpleWriter(str(path), header=header, overwrite=True) as writer:
        for node_id, lon, lat in nodes:
            writer.add_node(osmium.osm.mutable.Node(id=node_id, location=(lon, lat)))
        for way_id, refs, tags in ways:
            writer.add_way(osmium.osm.mutable.Way(id=way_id, nodes=refs, tags=tags))


class _OverpassJsonCollector(osmium.SimpleHandler):
    """Test-only parity oracle for OSMnx's Overpass response parser."""

    def __init__(self) -> None:
        super().__init__()
        self.elements: list[dict[str, Any]] = []

    def node(self, node: Any) -> None:
        element: dict[str, Any] = {
            "type": "node",
            "id": node.id,
            "lat": node.location.lat,
            "lon": node.location.lon,
        }
        if tags := dict(node.tags):
            element["tags"] = tags
        self.elements.append(element)

    def way(self, way: Any) -> None:
        element: dict[str, Any] = {
            "type": "way",
            "id": way.id,
            "nodes": [node.ref for node in way.nodes],
        }
        if tags := dict(way.tags):
            element["tags"] = tags
        self.elements.append(element)


@pytest.mark.unit
def test_read_metadata_and_coverage() -> None:
    path = (
        Path(__file__).parents[2]
        / "src/ghsci/loaders/data/las_palmas_2025_osm_20260728.pbf"
    )
    metadata = read_pbf_metadata(path)
    assert metadata.replication_timestamp == "2026-07-28T20:21:00Z"
    validate_pbf_coverage(metadata, (-15.5, 28.02, -15.4, 28.18))


@pytest.mark.unit
def test_coverage_fails_closed() -> None:
    path = (
        Path(__file__).parents[2]
        / "src/ghsci/loaders/data/las_palmas_2025_osm_20260728.pbf"
    )
    metadata = read_pbf_metadata(path)
    with pytest.raises(NetworkExtractionError) as exc:
        validate_pbf_coverage(metadata, (-15.56, 27.97, -15.34, 28.23))
    assert exc.value.error_code == "osm_source_coverage_insufficient"


@pytest.mark.unit
def test_extract_filters_ways_and_keeps_all_references(tmp_path: Path) -> None:
    source = tmp_path / "source.osm.pbf"
    _write_pbf(
        source,
        # Node 2 lies outside the requested bbox but belongs to an intersecting
        # way, so complete-way extraction must retain it.
        nodes=[(1, 0.1, 0.1), (2, 0.8, 0.8), (3, 0.3, 0.3)],
        ways=[
            (10, [1, 2], {"highway": "residential", "name": "Kept"}),
            (11, [2, 3], {"highway": "motorway", "name": "Dropped"}),
        ],
    )
    xml, manifest = extract_network_xml(
        source_pbf=source,
        required_bounds=(0.05, 0.05, 0.35, 0.35),
        profile=NETWORK_PROFILES["ghsci_pedestrian"],
        work_dir=tmp_path / "work",
    )
    assert xml.is_file()
    assert manifest.selected_ways == 1
    assert manifest.selected_nodes == 2

    import osmnx as ox

    graph = ox.graph_from_xml(xml, bidirectional=True, simplify=False, retain_all=True)
    assert set(graph.nodes) == {1, 2}
    assert graph.number_of_edges() == 2
    assert {data["osmid"] for _, _, data in graph.edges(data=True)} == {10}


@pytest.mark.unit
def test_incomplete_matching_way_fails_instead_of_dropping(tmp_path: Path) -> None:
    source = tmp_path / "source.osm.pbf"
    _write_pbf(
        source,
        nodes=[(1, 0.1, 0.1)],
        ways=[(10, [1, 999], {"highway": "residential"})],
    )
    with pytest.raises(NetworkExtractionError) as exc:
        extract_network_xml(
            source_pbf=source,
            required_bounds=(0.05, 0.05, 0.2, 0.2),
            profile=NETWORK_PROFILES["ghsci_pedestrian"],
            work_dir=tmp_path / "work",
        )
    assert exc.value.error_code == "osm_incomplete_way_references"
    assert exc.value.context["missing_node_count"] == 1


@pytest.mark.unit
def test_xml_and_overpass_parsers_produce_identical_raw_topology(
    tmp_path: Path,
) -> None:
    """The production XML handoff must preserve Overpass/OSMnx topology."""

    import osmnx as ox
    from osmnx.graph import _create_graph

    from ghsci.loaders.builtins.network import _osmnx_profile_settings

    source = tmp_path / "source.osm.pbf"
    _write_pbf(
        source,
        nodes=[
            (1, 0.10, 0.10),
            (2, 0.11, 0.10),
            (3, 0.12, 0.10),
            (4, 0.11, 0.11),
        ],
        ways=[
            (10, [1, 2, 3], {"highway": "residential", "name": "Main"}),
            (11, [2, 4], {"highway": "footway", "name": "Branch"}),
        ],
    )
    profile = NETWORK_PROFILES["ghsci_pedestrian"]
    xml, _ = extract_network_xml(
        source_pbf=source,
        required_bounds=(0.05, 0.05, 0.2, 0.2),
        profile=profile,
        work_dir=tmp_path / "work",
    )
    collector = _OverpassJsonCollector()
    collector.apply_file(str(xml), locations=False)

    with _osmnx_profile_settings(profile):
        xml_graph = ox.graph_from_xml(
            xml, bidirectional=True, simplify=False, retain_all=True
        )
        json_graph = _create_graph(
            [{"elements": collector.elements}], bidirectional=True
        )

    assert set(xml_graph.nodes) == set(json_graph.nodes)
    assert set(xml_graph.edges(keys=True)) == set(json_graph.edges(keys=True))
    for node_id in xml_graph.nodes:
        assert xml_graph.nodes[node_id] == json_graph.nodes[node_id]
    for edge_id in xml_graph.edges(keys=True):
        assert xml_graph.edges[edge_id] == json_graph.edges[edge_id]


@pytest.mark.unit
def test_network_loader_builds_canonical_osmnx_graph_from_pbf(tmp_path: Path) -> None:
    import shapely.geometry as sg

    from ghsci.loaders.builtins.network import (
        NetworkLoader,
        NetworkLoaderParams,
        semantic_graph_sha256,
    )

    source = tmp_path / "source.osm.pbf"
    _write_pbf(
        source,
        nodes=[
            (1, 0.10, 0.10),
            (2, 0.11, 0.10),
            (3, 0.12, 0.10),
            (4, 0.11, 0.11),
        ],
        ways=[
            (10, [1, 2, 3], {"highway": "residential", "name": "Main"}),
            (11, [2, 4], {"highway": "footway", "name": "Branch"}),
        ],
    )
    params = NetworkLoaderParams(
        feature_type_id="00000000-0000-0000-0000-000000000001",
        target_crs="EPSG:3857",
    )
    graph, manifest = NetworkLoader()._build_graph(
        pbf_path=source,
        region_polygon=sg.box(0.08, 0.08, 0.14, 0.14),
        params=params,
        target_crs="EPSG:3857",
        work_dir=tmp_path / "network",
    )
    assert graph.number_of_nodes() == 4
    assert graph.number_of_edges() == 6
    assert all("street_count" in data for _, data in graph.nodes(data=True))
    assert manifest.selected_ways == 2
    assert len(semantic_graph_sha256(graph)) == 64


@pytest.mark.unit
def test_columnar_matches_legacy_for_high_latitude_directed_topology(
    tmp_path: Path,
) -> None:
    """Synthetic Tromsø-like geometry exercises projection and drive direction.

    This is adversarial coverage, not a substitute for the real high-latitude
    city fixture required by the rollout matrix.
    """
    import geopandas as gpd
    import shapely.geometry as sg

    from ghsci.loaders.builtins.network import (
        NetworkLoader,
        NetworkLoaderParams,
        _guard_polygon,
    )
    from ghsci.loaders.builtins.osm_network_extract import PbfMetadata
    from ghsci.spatial.columnar_network import semantic_network_tables_sha256
    from ghsci.spatial.network_io import (
        write_network_parquet,
        write_network_tables_parquet,
    )

    source = tmp_path / "high-latitude.osm.pbf"
    _write_pbf(
        source,
        nodes=[
            (1, 18.9000, 69.6400),
            (2, 18.9010, 69.6400),
            (3, 18.9010, 69.6410),
            (4, 18.9000, 69.6410),
            (5, 18.9020, 69.6400),
            (6, 18.9015, 69.6415),
            (7, 18.9005, 69.6415),
        ],
        ways=[
            (
                10,
                [1, 2, 3, 4, 1],
                {"highway": "residential", "oneway": "yes"},
            ),
            (11, [1, 2], {"highway": "residential", "oneway": "-1"}),
            (12, [2, 5], {"highway": "residential"}),
            (
                13,
                [3, 6, 7, 3],
                {"highway": "residential", "junction": "roundabout"},
            ),
        ],
    )
    region = sg.box(18.8990, 69.6390, 18.9030, 69.6430)
    params = NetworkLoaderParams(
        feature_type_id="00000000-0000-0000-0000-000000000001",
        profile="driving",
        target_crs="EPSG:32634",
    )
    loader = NetworkLoader()
    guard = _guard_polygon(region)
    min_x, min_y, max_x, max_y = guard.bounds
    required_bounds = (float(min_x), float(min_y), float(max_x), float(max_y))
    legacy, _ = loader._build_graph(  # noqa: SLF001
        pbf_path=source,
        region_polygon=region,
        params=params,
        target_crs="EPSG:32634",
        work_dir=tmp_path / "legacy-work",
        required_bounds=required_bounds,
        source_metadata=PbfMetadata(bounds=required_bounds, replication_timestamp=None),
    )
    columnar = loader._build_columnar(  # noqa: SLF001
        pbf_path=source,
        region_polygon=region,
        guarded_polygon=guard,
        params=params.model_copy(update={"builder_backend": "columnar_v1"}),
        target_crs="EPSG:32634",
        work_dir=tmp_path / "columnar-work",
    )
    write_network_parquet(
        legacy, tmp_path / "legacy-nodes.parquet", tmp_path / "legacy-edges.parquet"
    )
    write_network_tables_parquet(
        columnar.nodes,
        columnar.edges,
        tmp_path / "columnar-nodes.parquet",
        tmp_path / "columnar-edges.parquet",
    )
    legacy_nodes = gpd.read_parquet(tmp_path / "legacy-nodes.parquet")
    legacy_edges = gpd.read_parquet(tmp_path / "legacy-edges.parquet")

    assert len(columnar.nodes) == len(legacy_nodes)
    assert len(columnar.edges) == len(legacy_edges)
    candidate_nodes = columnar.nodes.sort_values("osmid").reset_index(drop=True)
    oracle_nodes = legacy_nodes.sort_values("osmid").reset_index(drop=True)
    assert candidate_nodes.osmid.tolist() == oracle_nodes.osmid.tolist()
    assert np.array_equal(candidate_nodes.street_count, oracle_nodes.street_count)
    assert np.array_equal(
        candidate_nodes.geometry.to_wkb(), oracle_nodes.geometry.to_wkb()
    )
    candidate_endpoints = Counter(
        (int(row.u), int(row.v), float(row.length))
        for row in columnar.edges.itertuples()
    )
    oracle_endpoints = Counter(
        (int(row.u), int(row.v), float(row.length)) for row in legacy_edges.itertuples()
    )
    assert candidate_endpoints == oracle_endpoints
    candidate_edges = Counter(
        (int(row.u), int(row.v), float(row.length), row.geometry.wkb)
        for row in columnar.edges.itertuples()
    )
    oracle_edges = Counter(
        (int(row.u), int(row.v), float(row.length), row.geometry.wkb)
        for row in legacy_edges.itertuples()
    )
    assert candidate_edges == oracle_edges
    assert semantic_network_tables_sha256(
        columnar.nodes, columnar.edges
    ) == semantic_network_tables_sha256(legacy_nodes, legacy_edges)


@pytest.mark.unit
def test_columnar_recomputes_street_count_after_guarded_simplification(
    tmp_path: Path,
) -> None:
    """A removed degree-two node must not leave a raw-graph street count."""
    import geopandas as gpd
    import shapely.geometry as sg

    from ghsci.loaders.builtins.network import (
        NetworkLoader,
        NetworkLoaderParams,
        _guard_polygon,
    )
    from ghsci.loaders.builtins.osm_network_extract import PbfMetadata
    from ghsci.spatial.network_io import write_network_parquet

    source = tmp_path / "directed-simplification.osm.pbf"
    _write_pbf(
        source,
        nodes=[
            (1, 7.0000, 45.0000),
            (2, 7.0010, 45.0000),
            (3, 7.0020, 45.0000),
            (4, 7.0010, 45.0010),
        ],
        ways=[
            (10, [1, 2, 3], {"highway": "residential", "oneway": "yes"}),
            (11, [4, 2], {"highway": "residential", "oneway": "yes"}),
            (12, [2, 4], {"highway": "residential", "oneway": "yes"}),
        ],
    )
    region = sg.box(6.9990, 44.9990, 7.0030, 45.0020)
    params = NetworkLoaderParams(
        feature_type_id="00000000-0000-0000-0000-000000000001",
        profile="driving",
        target_crs="EPSG:32632",
    )
    loader = NetworkLoader()
    guard = _guard_polygon(region)
    required_bounds = tuple(float(value) for value in guard.bounds)
    legacy, _ = loader._build_graph(  # noqa: SLF001
        pbf_path=source,
        region_polygon=region,
        params=params,
        target_crs="EPSG:32632",
        work_dir=tmp_path / "legacy-work",
        required_bounds=required_bounds,
        source_metadata=PbfMetadata(bounds=required_bounds, replication_timestamp=None),
    )
    candidate = loader._build_columnar(  # noqa: SLF001
        pbf_path=source,
        region_polygon=region,
        guarded_polygon=guard,
        params=params.model_copy(update={"builder_backend": "columnar_v1"}),
        target_crs="EPSG:32632",
        work_dir=tmp_path / "columnar-work",
    )
    write_network_parquet(
        legacy, tmp_path / "legacy-nodes.parquet", tmp_path / "legacy-edges.parquet"
    )
    legacy_nodes = gpd.read_parquet(tmp_path / "legacy-nodes.parquet")
    expected = legacy_nodes.set_index("osmid")["street_count"].sort_index()
    actual = candidate.nodes.set_index("osmid")["street_count"].sort_index()
    assert actual.to_dict() == expected.to_dict()


@pytest.mark.unit
def test_columnar_street_count_collapses_parallel_directed_self_loops() -> None:
    import geopandas as gpd
    import shapely.geometry as sg

    from ghsci.spatial.columnar_network import _street_counts_from_directed_edges

    edges = gpd.GeoDataFrame(
        {
            "u": [1, 1, 1],
            "v": [1, 1, 2],
        },
        geometry=[
            sg.LineString([(0, 0), (1, 1), (0, 0)]),
            sg.LineString([(0, 0), (-1, 1), (0, 0)]),
            sg.LineString([(0, 0), (2, 0)]),
        ],
        crs="EPSG:4326",
    )

    # OSMnx's keyless self-loop set contributes two incidences, plus the
    # ordinary edge: three streets at node 1 and one at node 2.
    assert _street_counts_from_directed_edges(edges).to_dict() == {1: 3, 2: 1}
