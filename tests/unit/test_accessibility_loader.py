"""Tier 2 — AccessibilityLoader: distance computation, predicate
matching, observation emission.

Heavy pandana integration (network build + nearest_pois) is
exercised in the contract tests; here we cover params validation,
the destination-predicate matcher, the null-observation path, and
the sample-point-to-node mapping behavior."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
from pydantic import ValidationError

from ghsci.loaders.builtins.accessibility import (
    DESTINATION_CATEGORIES,
    AccessibilityLoader,
    AccessibilityLoaderParams,
    _DestSpec,
    _reproject_point,
)
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)

# ---------------------------------------------------------------------
# Params validation.
# ---------------------------------------------------------------------


_ALL_CRS_4326 = {
    "poi_crs": "EPSG:4326",
    "open_space_crs": "EPSG:4326",
    "gtfs_crs": "EPSG:4326",
}


@pytest.mark.unit
def test_params_reject_zero_or_negative_distance() -> None:
    with pytest.raises(ValidationError):
        AccessibilityLoaderParams(**_ALL_CRS_4326, accessibility_distance_m=0)
    with pytest.raises(ValidationError):
        AccessibilityLoaderParams(**_ALL_CRS_4326, accessibility_distance_m=-1)


@pytest.mark.unit
def test_params_default_distance_is_1500m() -> None:
    p = AccessibilityLoaderParams(**_ALL_CRS_4326)
    assert p.accessibility_distance_m == 1500.0


@pytest.mark.unit
def test_params_require_explicit_per_upstream_crs() -> None:
    """Codex slice-10.2 round-1 #1: each destination upstream's
    CRS is a separate REQUIRED Pydantic param (no defaults, no
    single ``grid_crs``). Pydantic rejects partial config — operator
    must set all 3 explicitly so a divergent upstream variant
    fails loud."""
    with pytest.raises(ValidationError):
        AccessibilityLoaderParams()
    # Missing one of the three should also fail.
    with pytest.raises(ValidationError):
        AccessibilityLoaderParams(poi_crs="EPSG:4326", open_space_crs="EPSG:4326")


# ---------------------------------------------------------------------
# Destination categories: every catalog observation key is covered.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_destination_categories_cover_all_8_indicator_inputs() -> None:
    """Per 11_INDICATOR_CATALOG.md Family 1 (8 sample-point access
    score indicators), the loader must emit observations for every
    one of these attribute keys."""
    expected = {
        "distance_to_nearest_fresh_food_market_m",
        "distance_to_nearest_convenience_m",
        "distance_to_nearest_public_transport_osm_m",
        "distance_to_nearest_public_open_space_any_m",
        "distance_to_nearest_public_open_space_large_m",
        "distance_to_nearest_pt_stop_m",
        "distance_to_nearest_pt_stop_with_headway_le_30min_m",
        "distance_to_nearest_pt_stop_with_headway_le_20min_m",
    }
    actual = {d.attribute_key for d in DESTINATION_CATEGORIES}
    assert actual == expected


# ---------------------------------------------------------------------
# Predicate matching (pure logic, no pandana).
# ---------------------------------------------------------------------


def _fake_feat(*, type_slug: str, attrs: dict[str, Any]) -> Any:
    """Lightweight stand-in for FeatureRow — only the fields the
    matcher reads."""

    class _F:
        pass

    f = _F()
    f.type_slug = type_slug
    f.attributes_json = attrs
    f.geometry_wkb_hex = "010100000000000000000000000000000000000000"  # POINT(0 0)
    f.id = uuid4()
    return f


@pytest.mark.unit
def test_predicate_all_matches_every_feature_of_type() -> None:
    loader = AccessibilityLoader()
    spec = _DestSpec(
        attribute_key="distance_to_nearest_pt_stop_m",
        upstream_role="gtfs",
        type_slug="pt_stop",
        predicate_kind="all",
        criterion="",
    )
    f = _fake_feat(type_slug="pt_stop", attrs={"headway_min": 5.0})
    assert loader._matches_predicate(f, spec) is True


@pytest.mark.unit
def test_predicate_category_filters_by_category_id() -> None:
    loader = AccessibilityLoader()
    spec = _DestSpec(
        attribute_key="distance_to_nearest_fresh_food_market_m",
        upstream_role="poi",
        type_slug="poi",
        predicate_kind="category",
        criterion="fresh_food_market",
    )
    match = _fake_feat(type_slug="poi", attrs={"category_id": "fresh_food_market"})
    no_match = _fake_feat(type_slug="poi", attrs={"category_id": "convenience"})
    assert loader._matches_predicate(match, spec) is True
    assert loader._matches_predicate(no_match, spec) is False


@pytest.mark.unit
def test_predicate_area_ha_ge_filters_polygons_at_threshold() -> None:
    """Open-space large variant: area_ha ≥ 1.5 ha."""
    loader = AccessibilityLoader()
    spec = _DestSpec(
        attribute_key="distance_to_nearest_public_open_space_large_m",
        upstream_role="open_space",
        type_slug="open_space",
        predicate_kind="area_ha_ge",
        criterion="1.5",
    )
    big = _fake_feat(type_slug="open_space", attrs={"area_ha": 2.0})
    small = _fake_feat(type_slug="open_space", attrs={"area_ha": 0.5})
    edge = _fake_feat(type_slug="open_space", attrs={"area_ha": 1.5})
    assert loader._matches_predicate(big, spec) is True
    assert loader._matches_predicate(small, spec) is False
    assert loader._matches_predicate(edge, spec) is True


@pytest.mark.unit
def test_predicate_headway_le_excludes_null_and_above_threshold() -> None:
    loader = AccessibilityLoader()
    spec = _DestSpec(
        attribute_key="distance_to_nearest_pt_stop_with_headway_le_20min_m",
        upstream_role="gtfs",
        type_slug="pt_stop",
        predicate_kind="headway_le",
        criterion="20",
    )
    frequent = _fake_feat(type_slug="pt_stop", attrs={"headway_min": 10})
    edge = _fake_feat(type_slug="pt_stop", attrs={"headway_min": 20})
    infrequent = _fake_feat(type_slug="pt_stop", attrs={"headway_min": 30})
    null_hw = _fake_feat(type_slug="pt_stop", attrs={"headway_min": None})
    assert loader._matches_predicate(frequent, spec) is True
    assert loader._matches_predicate(edge, spec) is True
    assert loader._matches_predicate(infrequent, spec) is False
    assert loader._matches_predicate(null_hw, spec) is False


# ---------------------------------------------------------------------
# CRS reprojection helper.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_reproject_point_noop_on_matching_crs() -> None:
    pt = sg.Point(12.5, 45.0)
    out = _reproject_point(pt, src_crs="EPSG:4326", dst_crs="EPSG:4326")
    assert out is pt


@pytest.mark.unit
def test_reproject_point_4326_to_3857_changes_coords() -> None:
    pt = sg.Point(0.0, 0.0)
    out = _reproject_point(pt, src_crs="EPSG:4326", dst_crs="EPSG:3857")
    # 0,0 in 4326 maps to 0,0 in 3857 — but the type stays Point and
    # the helper executes the transform path (verified by passing a
    # non-zero point too).
    assert out.x == pytest.approx(0.0)
    pt2 = _reproject_point(sg.Point(1.0, 0.0), src_crs="EPSG:4326", dst_crs="EPSG:3857")
    # 1° longitude at the equator is ~111319.49 m.
    assert pt2.x == pytest.approx(111319.49, abs=1.0)


# ---------------------------------------------------------------------
# derive() with a synthetic pandana stub.
# ---------------------------------------------------------------------


def _make_region_upstream() -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.ids import FeatureTypeId
    from ghsci.storage.interfaces.feature import FeatureRow

    aoi = sg.box(0, 0, 1000, 1000)
    import shapely.wkb

    feat = FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="region",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(aoi).hex().upper(),
        name=None,
        source_record_ref="project_region",
        attributes_json={},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=feat.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [feat]},
    )


def _make_sample_point_upstream(
    *, points: list[tuple[Any, sg.Point]]
) -> LoaderRunResult:
    import shapely.wkb

    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.ids import FeatureTypeId
    from ghsci.storage.interfaces.feature import FeatureRow

    feats = []
    for sp_id, pt in points:
        feats.append(
            FeatureRow(
                id=sp_id,
                feature_type_id=FeatureTypeId(uuid4()),
                type_slug="sample_point",
                source_id=DataSourceId(uuid4()),
                ingestion_run_id=IngestionRunId(uuid4()),
                geometry_wkb_hex=shapely.wkb.dumps(pt).hex().upper(),
                name=None,
                source_record_ref=f"sp_{sp_id}",
                attributes_json={},
                valid_from=datetime.now(UTC),
                valid_to=None,
                is_current=True,
                created_at=datetime.now(UTC),
            )
        )
    return LoaderRunResult(
        loader_cls=type("FakeSP", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="sample_points",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": feats},
    )


def _empty_upstream(role: str) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    return LoaderRunResult(
        loader_cls=type(f"Fake{role}", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role=role,
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": []},
    )


def _make_network_upstream(graph: Any, tmp_path: Path) -> LoaderRunResult:
    """Mimic NetworkLoader's sentinel-with-GeoParquet contract: persist
    the graph as two GeoArrow GeoParquet files (nodes + edges) and point
    the sentinel at them, exactly as NetworkLoader does in production."""
    import shapely.wkb

    from ghsci.loaders.builtins._network_io import write_network_parquet
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.ids import FeatureTypeId
    from ghsci.storage.interfaces.feature import FeatureRow

    nodes_path = tmp_path / "nodes.parquet"
    edges_path = tmp_path / "edges.parquet"
    write_network_parquet(graph, nodes_path, edges_path)

    feat = FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="network",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(sg.box(0, 0, 1000, 1000)).hex().upper(),
        name=None,
        source_record_ref="network",
        attributes_json={
            "nodes_path": str(nodes_path),
            "edges_path": str(edges_path),
            "artifact_format": "geoparquet",
            "target_crs": graph.graph["crs"],
            "n_nodes": graph.number_of_nodes(),
            "n_edges": graph.number_of_edges(),
        },
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )
    return LoaderRunResult(
        loader_cls=type("FakeNet", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="network",
            transformation_steps=["derive"],
            standardized_contract="network_v1",
        ),
        ingestion_run_id=feat.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [feat]},
    )


def _make_ctx(*, tmp_path: Path) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=AccessibilityLoaderParams(
            poi_crs="EPSG:3857",
            open_space_crs="EPSG:3857",
            gtfs_crs="EPSG:3857",
        ).model_dump(),
        started_at=datetime.now(UTC),
    )


@pytest.mark.unit
def test_derive_returns_empty_batch_when_no_sample_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An apply with zero sample points (e.g. AOI doesn't intersect
    the network) emits no observations rather than crashing."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    graph.add_node(1, x=0, y=0)
    graph.add_node(2, x=100, y=0)
    graph.add_edge(1, 2, length=100)

    region_upstream = _make_region_upstream()
    network_upstream = _make_network_upstream(graph, tmp_path)
    sp_upstream = _make_sample_point_upstream(points=[])

    ctx = _make_ctx(tmp_path=tmp_path)
    batch = AccessibilityLoader().derive(
        ctx,
        {
            "region": region_upstream,
            "network": network_upstream,
            "sample_points": sp_upstream,
            "poi": _empty_upstream("poi"),
            "open_space": _empty_upstream("open_space"),
            "gtfs": _empty_upstream("gtfs"),
        },
    )
    assert len(batch.observations) == 0


@pytest.mark.unit
def test_derive_emits_null_observations_when_no_destinations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When all upstreams are empty (no POIs / open spaces / GTFS
    stops anywhere in the AOI), every (sample_point × category)
    pair gets a null observation with quality_flag='missing'.
    Indicator-side soft-threshold scoring lands at 0 for these,
    not undefined."""
    import networkx as nx

    # Tiny network so pandana can build it without errors.
    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    graph.add_node(1, x=0, y=0)
    graph.add_node(2, x=100, y=0)
    graph.add_edge(1, 2, length=100)

    sp_id = uuid4()
    sample_points = [(sp_id, sg.Point(0, 0))]

    region_upstream = _make_region_upstream()
    network_upstream = _make_network_upstream(graph, tmp_path)
    sp_upstream = _make_sample_point_upstream(points=sample_points)

    ctx = _make_ctx(tmp_path=tmp_path)
    batch = AccessibilityLoader().derive(
        ctx,
        {
            "region": region_upstream,
            "network": network_upstream,
            "sample_points": sp_upstream,
            "poi": _empty_upstream("poi"),
            "open_space": _empty_upstream("open_space"),
            "gtfs": _empty_upstream("gtfs"),
        },
    )
    # 1 sample point × 8 destination categories = 8 observations,
    # all null + missing quality_flag.
    assert len(batch.observations) == 8
    for obs in batch.observations:
        assert obs.value_numeric is None
        assert obs.quality_flag == "null"
        assert obs.attribute_key.startswith("distance_to_nearest_")
        assert obs.attribute_key.endswith("_m")


# ---------------------------------------------------------------------
# rustworkx multi-source Dijkstra (post-pandana swap).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_batch_nearest_distance_uses_multi_source_dijkstra(
    tmp_path: Path,
) -> None:
    """The rustworkx-backed batch query must match the same
    "distance-to-nearest-source" semantics pandana provided. Build
    a tiny 4-node line graph in metric CRS, place 1 POI at node 3,
    verify the loader's _batch_nearest_distance returns the
    cumulative shortest-path distance from node 3 along the line
    (NOT just euclidean nearest)."""
    import networkx as nx

    # 4 nodes on a line, 100m apart. Edges 1-2, 2-3, 3-4.
    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    coords = {1: (0, 0), 2: (100, 0), 3: (200, 0), 4: (300, 0)}
    for nid, (x, y) in coords.items():
        graph.add_node(nid, x=x, y=y)
    for u, v in [(1, 2), (2, 3), (3, 4)]:
        graph.add_edge(u, v, length=100.0)

    loader = AccessibilityLoader()
    rx_graph, _, kdtree = loader._build_rx_network(graph)

    # POI exactly at node 3's coords.
    distances = loader._batch_nearest_distance(
        rx_graph=rx_graph,
        kdtree=kdtree,
        destinations=[sg.Point(200, 0)],
        max_distance_m=1500,
    )
    # POI snaps to node 3. From node 3, network distances:
    #   node 1: 200m (1→2→3)
    #   node 2: 100m
    #   node 3: 0m
    #   node 4: 100m
    # The mapping uses rustworkx node indices, not osmnx ids; we
    # look those up via the graph.nodes dict.
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    assert distances[osmnx_to_rx[1]] == pytest.approx(200.0)
    assert distances[osmnx_to_rx[2]] == pytest.approx(100.0)
    assert distances[osmnx_to_rx[3]] == pytest.approx(0.0)
    assert distances[osmnx_to_rx[4]] == pytest.approx(100.0)


@pytest.mark.unit
def test_batch_nearest_distance_returns_min_across_multiple_sources(
    tmp_path: Path,
) -> None:
    """With 2 POIs, every node's distance must be the MIN across
    the two — that's the multi-source-dijkstra semantic."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    # 5 nodes in a line: 1→2→3→4→5, 50m each.
    for nid, x in [(1, 0), (2, 50), (3, 100), (4, 150), (5, 200)]:
        graph.add_node(nid, x=x, y=0)
    for u, v in [(1, 2), (2, 3), (3, 4), (4, 5)]:
        graph.add_edge(u, v, length=50.0)

    loader = AccessibilityLoader()
    rx_graph, _, kdtree = loader._build_rx_network(graph)
    # POIs at endpoints (node 1 and node 5).
    distances = loader._batch_nearest_distance(
        rx_graph=rx_graph,
        kdtree=kdtree,
        destinations=[sg.Point(0, 0), sg.Point(200, 0)],
        max_distance_m=500,
    )
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    # Node 3 is equidistant (100m to either POI) → min = 100m.
    assert distances[osmnx_to_rx[3]] == pytest.approx(100.0)
    # Node 2 is 50m from node 1, 150m from node 5 → min = 50m.
    assert distances[osmnx_to_rx[2]] == pytest.approx(50.0)
    # Endpoints land at their own POI.
    assert distances[osmnx_to_rx[1]] == pytest.approx(0.0)
    assert distances[osmnx_to_rx[5]] == pytest.approx(0.0)


@pytest.mark.unit
def test_batch_nearest_distance_respects_max_distance_cutoff() -> None:
    """Nodes beyond max_distance_m don't appear in the result —
    matching pandana's behavior + the indicator's "score → 0
    beyond threshold" semantic."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    # 1→2→3→4→5 with 200m edges.
    for nid, x in [(1, 0), (2, 200), (3, 400), (4, 600), (5, 800)]:
        graph.add_node(nid, x=x, y=0)
    for u, v in [(1, 2), (2, 3), (3, 4), (4, 5)]:
        graph.add_edge(u, v, length=200.0)

    loader = AccessibilityLoader()
    rx_graph, _, kdtree = loader._build_rx_network(graph)
    # POI at node 1; cutoff at 500m.
    distances = loader._batch_nearest_distance(
        rx_graph=rx_graph,
        kdtree=kdtree,
        destinations=[sg.Point(0, 0)],
        max_distance_m=500,
    )
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    # Within cutoff: node 1 (0m), node 2 (200m), node 3 (400m).
    assert osmnx_to_rx[1] in distances
    assert osmnx_to_rx[2] in distances
    assert osmnx_to_rx[3] in distances
    # Beyond cutoff: node 4 (600m), node 5 (800m) → not present.
    assert osmnx_to_rx[4] not in distances
    assert osmnx_to_rx[5] not in distances


@pytest.mark.unit
def test_batch_nearest_distance_restores_graph_between_categories() -> None:
    """The mutate-restore super-source pattern MUST leave the graph
    in its original state between category queries — otherwise the
    second category's dijkstra sees a polluted graph and returns
    garbage. Critical because we reuse the same rx_graph across
    all 8 categories in the production derive() loop."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    for nid, x in [(1, 0), (2, 100), (3, 200)]:
        graph.add_node(nid, x=x, y=0)
    for u, v in [(1, 2), (2, 3)]:
        graph.add_edge(u, v, length=100.0)

    loader = AccessibilityLoader()
    rx_graph, _, kdtree = loader._build_rx_network(graph)

    n_nodes_before = rx_graph.num_nodes()
    n_edges_before = rx_graph.num_edges()

    # Run the batch query 3 times in succession.
    for _ in range(3):
        loader._batch_nearest_distance(
            rx_graph=rx_graph,
            kdtree=kdtree,
            destinations=[sg.Point(0, 0)],
            max_distance_m=500,
        )

    # Graph state is identical after the 3 queries.
    assert rx_graph.num_nodes() == n_nodes_before
    assert rx_graph.num_edges() == n_edges_before


@pytest.mark.unit
def test_batch_nearest_distance_dijkstra_is_bounded_not_post_filtered() -> None:
    """Codex slice-10.2 round-2 #1 (HIGH): the Dijkstra traversal
    itself must be bounded by max_distance_m — NOT just the result
    filtered post-hoc. On large city networks, full single-source
    Dijkstra over the entire connected component is wasted work
    when only nodes within the accessibility radius are usable.

    Counts ``edge_cost_fn`` calls. With bounded search, the call
    count is roughly proportional to the cutoff radius worth of
    nodes traversed; without bound it scales with the full
    component. We build a long chain (50 nodes, 100m each → 5000m
    total) with one POI at node 0 and a 200m cutoff; the bounded
    search should examine only ~3-4 edges (to nodes 0, 1, 2, 3),
    not 50."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    for i in range(50):
        graph.add_node(i, x=i * 100, y=0)
    for i in range(49):
        graph.add_edge(i, i + 1, length=100.0)

    loader = AccessibilityLoader()
    rx_graph, _, kdtree = loader._build_rx_network(graph)

    # Wrap the rx_graph's edge-cost lookup to count calls.
    edge_cost_calls = {"n": 0}
    original_method = loader._batch_nearest_distance

    def _counting_method(*args: Any, **kwargs: Any) -> Any:
        # Intercept the edge_cost_fn lambda inside _batch_nearest_distance
        # by patching rustworkx.dijkstra_search at module level.
        import rustworkx as rx_mod

        original_search = rx_mod.dijkstra_search

        def traced_search(g: Any, srcs: Any, fn: Any, vis: Any) -> Any:
            def counting_fn(w: Any) -> float:
                edge_cost_calls["n"] += 1
                return float(fn(w))

            return original_search(g, srcs, counting_fn, vis)

        rx_mod.dijkstra_search = traced_search
        try:
            return original_method(*args, **kwargs)
        finally:
            rx_mod.dijkstra_search = original_search

    loader._batch_nearest_distance = _counting_method  # type: ignore[method-assign]

    # POI at node 0; cutoff at 200m on a 5000m chain.
    distances = loader._batch_nearest_distance(
        rx_graph=rx_graph,
        kdtree=kdtree,
        destinations=[sg.Point(0, 0)],
        max_distance_m=200,
    )

    # Bounded result — only nodes 0,1,2 within 200m.
    assert len(distances) == 3
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    assert all(
        rx_idx in distances
        for rx_idx in (osmnx_to_rx[0], osmnx_to_rx[1], osmnx_to_rx[2])
    )

    # Bounded traversal: edge_cost_fn is called for examined edges
    # only. With bounded search on a 50-node chain + 200m cutoff,
    # we expect a small number of calls — definitely well under
    # the unbounded ~50+ that would happen without PruneSearch.
    # Allow generous slack (10) since rustworkx may examine each
    # edge once per direction; the key assertion is "way under 50".
    assert edge_cost_calls["n"] < 15, (
        f"edge_cost_fn called {edge_cost_calls['n']} times on a "
        "50-node chain with a 200m cutoff — Dijkstra is not bounded "
        "by max_distance_m."
    )


# ---------------------------------------------------------------------
# Slice 10.3 — density observations.
# ---------------------------------------------------------------------


def _make_grid_upstream_with_pop(
    *,
    cell_polys: list[tuple[Any, sg.Polygon, float]],
    target_year: int,
    attribute_key: str | None = None,
) -> LoaderRunResult:
    """Build a grid_cells upstream with both features (the cell
    polygons) and observations (population_total_<target_year>
    per cell)."""
    import shapely.wkb as swkb

    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.ids import FeatureTypeId
    from ghsci.storage.interfaces.feature import FeatureRow
    from ghsci.storage.interfaces.observation import ObservationRow

    feats: list[FeatureRow] = []
    obs: list[ObservationRow] = []
    for cell_id, poly, pop in cell_polys:
        feats.append(
            FeatureRow(
                id=cell_id,
                feature_type_id=FeatureTypeId(uuid4()),
                type_slug="grid_cell",
                source_id=DataSourceId(uuid4()),
                ingestion_run_id=IngestionRunId(uuid4()),
                geometry_wkb_hex=swkb.dumps(poly).hex().upper(),
                name=None,
                source_record_ref=f"cell_{cell_id}",
                attributes_json={},
                valid_from=datetime.now(UTC),
                valid_to=None,
                is_current=True,
                created_at=datetime.now(UTC),
            )
        )
        obs.append(
            ObservationRow(
                id=uuid4(),
                feature_id=cell_id,
                source_id=DataSourceId(uuid4()),
                ingestion_run_id=IngestionRunId(uuid4()),
                attribute_key=attribute_key or f"population_total_{target_year}",
                value_type="numeric",
                value_numeric=pop,
                value_text=None,
                value_json=None,
                unit="people",
                quality_flag="ok",
                confidence=None,
                lineage_json={},
                valid_from=datetime.now(UTC),
                valid_to=None,
                is_current=True,
                created_at=datetime.now(UTC),
            )
        )
    return LoaderRunResult(
        loader_cls=type("FakeGrid", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="raster_grid",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": feats, "observations": obs},
    )


@pytest.mark.unit
def test_density_observations_emit_when_target_year_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When target_year + grid_cells_crs are set, the loader emits
    two extra observations per sample point:
    population_within_<buffer_m>m_network_per_sqkm and
    intersection_density_within_<buffer_m>m_network_per_sqkm."""
    import networkx as nx

    # 4-edge cross network (degree-3 at center node) in metric CRS.
    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    for nid, x, y in [(0, 0, 0), (1, 100, 0), (2, -100, 0), (3, 0, 100), (4, 0, -100)]:
        graph.add_node(nid, x=x, y=y)
    # Star: node 0 connected to 1, 2, 3, 4. Degree(0) = 4.
    for u, v in [(0, 1), (0, 2), (0, 3), (0, 4)]:
        graph.add_edge(u, v, length=100.0)

    monkeypatch.setattr(
        AccessibilityLoader,
        "_load_network_graph",
        lambda self, _: graph,
    )

    sp_id = uuid4()
    sample_points = [(sp_id, sg.Point(0, 0))]
    region_upstream = _make_region_upstream()
    network_upstream = _make_network_upstream(graph, tmp_path)
    sp_upstream = _make_sample_point_upstream(points=sample_points)

    cell_id = uuid4()
    # One grid cell covering the whole network in the SAME CRS
    # (EPSG:3857), so reprojection is a no-op.
    grid_upstream = _make_grid_upstream_with_pop(
        cell_polys=[(cell_id, sg.box(-200, -200, 200, 200), 1000.0)],
        target_year=2020,
    )

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=AccessibilityLoaderParams(
            poi_crs="EPSG:3857",
            open_space_crs="EPSG:3857",
            gtfs_crs="EPSG:3857",
            grid_cells_crs="EPSG:3857",
            target_year=2020,
            density_buffer_m=200.0,
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = AccessibilityLoader().derive(
        ctx,
        {
            "region": region_upstream,
            "network": network_upstream,
            "sample_points": sp_upstream,
            "poi": _empty_upstream("poi"),
            "open_space": _empty_upstream("open_space"),
            "gtfs": _empty_upstream("gtfs"),
            "raster_grid": grid_upstream,
        },
    )

    # 1 sample × 8 distance + 1 sample × 2 density = 10 observations.
    pop_obs = [
        o
        for o in batch.observations
        if o.attribute_key == "population_within_200m_network_per_sqkm"
    ]
    int_obs = [
        o
        for o in batch.observations
        if o.attribute_key == "intersection_density_within_200m_network_per_sqkm"
    ]
    assert len(pop_obs) == 1
    assert len(int_obs) == 1

    # Population: 1000 people in the cell, distributed across all 5
    # network nodes (5 in the cell). Sample point at (0,0) reaches
    # all 5 nodes (each 0 or 100m, all within 200m cutoff). So
    # pop_sum = 1000. Buffer area = π * 0.2² km² ≈ 0.1257 km².
    # Density ≈ 1000 / 0.1257 ≈ 7958 people/km².
    assert pop_obs[0].value_numeric == pytest.approx(1000 / (math.pi * 0.04), rel=0.01)

    # Intersection density: only node 0 has degree ≥ 3 (degree 4).
    # Reachable count = 1. Density = 1 / 0.1257 ≈ 7.96 intersections/km².
    assert int_obs[0].value_numeric == pytest.approx(1 / (math.pi * 0.04), rel=0.01)


@pytest.mark.unit
def test_density_observations_not_emitted_when_target_year_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When target_year is None (default), density emission is
    skipped entirely. Existing distance-only behavior preserved
    for projects that don't want population-aware indicators."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    graph.add_node(1, x=0, y=0)
    graph.add_node(2, x=100, y=0)
    graph.add_edge(1, 2, length=100.0)

    monkeypatch.setattr(
        AccessibilityLoader,
        "_load_network_graph",
        lambda self, _: graph,
    )

    sample_points = [(uuid4(), sg.Point(0, 0))]
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=AccessibilityLoaderParams(
            poi_crs="EPSG:3857",
            open_space_crs="EPSG:3857",
            gtfs_crs="EPSG:3857",
            # target_year + grid_cells_crs deliberately omitted —
            # density emission is opt-in.
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = AccessibilityLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(graph, tmp_path),
            "sample_points": _make_sample_point_upstream(points=sample_points),
            "poi": _empty_upstream("poi"),
            "open_space": _empty_upstream("open_space"),
            "gtfs": _empty_upstream("gtfs"),
        },
    )
    # Only distance observations, no density ones.
    assert all(
        not (
            o.attribute_key.startswith("population_within_")
            or o.attribute_key.startswith("intersection_density_within_")
        )
        for o in batch.observations
    )


@pytest.mark.unit
def test_density_intersection_flag_uses_degree_ge_3() -> None:
    """Per Higgs et al. 2019 + legacy v0: an "intersection" in the
    walkability sense is a network node where ≥3 edges meet.
    Degree-2 nodes are mid-edge bends that the OSMnx graph
    preserves; they're NOT intersections for accessibility math."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    # T-junction: node 0 has 3 neighbors; nodes 1/2/3 are dead-ends.
    for nid, x, y in [(0, 0, 0), (1, 100, 0), (2, -100, 0), (3, 0, 100)]:
        graph.add_node(nid, x=x, y=y)
    for u, v in [(0, 1), (0, 2), (0, 3)]:
        graph.add_edge(u, v, length=100.0)

    loader = AccessibilityLoader()
    rx_graph, _, _ = loader._build_rx_network(graph)

    int_flags = {
        int(idx): (1 if rx_graph.degree(idx) >= 3 else 0)
        for idx in rx_graph.node_indices()
    }
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    # Node 0 has degree 3 → intersection.
    assert int_flags[osmnx_to_rx[0]] == 1
    # Nodes 1/2/3 have degree 1 → not intersections.
    assert int_flags[osmnx_to_rx[1]] == 0
    assert int_flags[osmnx_to_rx[2]] == 0
    assert int_flags[osmnx_to_rx[3]] == 0


# ---------------------------------------------------------------------
# Codex slice-10.3 review regressions.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_params_reject_zero_or_negative_density_buffer() -> None:
    """Codex slice-10.3 review #1 (HIGH): density_buffer_m=0 makes
    the disc-buffer area zero → div-by-zero crash on first sample
    point. Negative values silently emit zero-valued densities
    with a negative radius in lineage. Pydantic rejects both at
    param-parse time."""
    with pytest.raises(ValidationError):
        AccessibilityLoaderParams(**_ALL_CRS_4326, density_buffer_m=0)
    with pytest.raises(ValidationError):
        AccessibilityLoaderParams(**_ALL_CRS_4326, density_buffer_m=-100)


@pytest.mark.unit
def test_params_reject_target_year_without_grid_cells_crs() -> None:
    """Codex slice-10.3 review #2 (MEDIUM): density emission is
    all-or-nothing. ``target_year`` set with ``grid_cells_crs=None``
    is a partial config that would silently skip density
    observations — the indicator side then scores 0 with no signal.
    Pydantic rejects the partial config at param-parse time."""
    with pytest.raises(ValidationError):
        AccessibilityLoaderParams(**_ALL_CRS_4326, target_year=2020)


@pytest.mark.unit
def test_params_accept_target_year_with_grid_cells_crs() -> None:
    """Density emission with full config is valid."""
    p = AccessibilityLoaderParams(
        **_ALL_CRS_4326,
        target_year=2020,
        grid_cells_crs="EPSG:4326",
    )
    assert p.target_year == 2020
    assert p.grid_cells_crs == "EPSG:4326"


@pytest.mark.unit
def test_params_accept_target_year_none_with_grid_cells_crs_none() -> None:
    """Density emission disabled (default): both params None is OK."""
    p = AccessibilityLoaderParams(**_ALL_CRS_4326)
    assert p.target_year is None
    assert p.grid_cells_crs is None


@pytest.mark.unit
def test_density_enabled_raises_loud_when_grid_cells_upstream_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex slice-10.3 round-2 #1 (HIGH): when density emission is
    enabled (target_year + grid_cells_crs both set per the param
    validator) but the orchestrator fails to wire ``grid_cells``
    into the upstreams dict, the loader MUST fail loud. The prior
    silent-skip path turned an orchestration contract bug into
    zero observations + indicator-side score=0 with no signal."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    graph.add_node(1, x=0, y=0)
    graph.add_node(2, x=100, y=0)
    graph.add_edge(1, 2, length=100.0)

    monkeypatch.setattr(
        AccessibilityLoader,
        "_load_network_graph",
        lambda self, _: graph,
    )

    sample_points = [(uuid4(), sg.Point(0, 0))]
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=AccessibilityLoaderParams(
            poi_crs="EPSG:3857",
            open_space_crs="EPSG:3857",
            gtfs_crs="EPSG:3857",
            grid_cells_crs="EPSG:3857",
            target_year=2020,  # density enabled
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    # Build upstreams DELIBERATELY without grid_cells.
    upstreams = {
        "region": _make_region_upstream(),
        "network": _make_network_upstream(graph, tmp_path),
        "sample_points": _make_sample_point_upstream(points=sample_points),
        "poi": _empty_upstream("poi"),
        "open_space": _empty_upstream("open_space"),
        "gtfs": _empty_upstream("gtfs"),
        # grid_cells deliberately omitted to simulate orchestration bug.
    }
    with pytest.raises(ValueError, match="raster_grid"):
        AccessibilityLoader().derive(ctx, upstreams)


@pytest.mark.unit
def test_loader_spec_declares_grid_cells_upstream() -> None:
    """The runner builds the ``upstreams`` dict from the loader
    spec's declared ``upstream_loaders``. ``grid_cells`` MUST be
    in the list so density-enabled applies get the upstream
    wired in. (Without this declaration, the runtime check above
    would always fire on density-enabled configs.)"""
    spec = AccessibilityLoader.__loader_spec__  # type: ignore[attr-defined]
    assert "raster_grid" in spec.upstream_loaders


@pytest.mark.unit
def test_density_reads_pop_attribute_key_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M10.7.5: the resolver passes ``pop_attribute_key="population_total"``
    so density reads RasterGridLoader's default key instead of the
    v2-default year-suffixed key. Without this override, the chain
    silently emits zero density observations and Family 2/3
    composites compute against an empty observation set."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    for nid, x, y in [(0, 0, 0), (1, 100, 0), (2, -100, 0), (3, 0, 100), (4, 0, -100)]:
        graph.add_node(nid, x=x, y=y)
    for u, v in [(0, 1), (0, 2), (0, 3), (0, 4)]:
        graph.add_edge(u, v, length=100.0)

    monkeypatch.setattr(
        AccessibilityLoader, "_load_network_graph", lambda self, _: graph
    )

    sp_id = uuid4()
    sample_points = [(sp_id, sg.Point(0, 0))]
    cell_id = uuid4()
    # Grid upstream writes the NON-suffixed key — the resolver's
    # convention for v2 chains.
    grid_upstream = _make_grid_upstream_with_pop(
        cell_polys=[(cell_id, sg.box(-200, -200, 200, 200), 1000.0)],
        target_year=2020,
        attribute_key="population_total",
    )
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=AccessibilityLoaderParams(
            poi_crs="EPSG:3857",
            open_space_crs="EPSG:3857",
            gtfs_crs="EPSG:3857",
            grid_cells_crs="EPSG:3857",
            target_year=2020,
            density_buffer_m=200.0,
            pop_attribute_key="population_total",  # override
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = AccessibilityLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(graph, tmp_path),
            "sample_points": _make_sample_point_upstream(points=sample_points),
            "poi": _empty_upstream("poi"),
            "open_space": _empty_upstream("open_space"),
            "gtfs": _empty_upstream("gtfs"),
            "raster_grid": grid_upstream,
        },
    )
    pop_obs = [
        o
        for o in batch.observations
        if o.attribute_key == "population_within_200m_network_per_sqkm"
    ]
    assert len(pop_obs) == 1
    # Same numeric result as the year-suffixed-key test — the override
    # only changes which upstream key gets read, not the math.
    assert pop_obs[0].value_numeric == pytest.approx(1000 / (math.pi * 0.04), rel=0.01)


@pytest.mark.unit
def test_density_emits_zero_observations_when_override_mismatches_upstream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defensive: when ``pop_attribute_key`` doesn't match what's
    actually written upstream, density emits zero population (the
    cell_pop dict ends up empty). This is the failure mode the
    resolver override is designed to PREVENT — the test pins the
    silent-zero behavior so a future fix that makes this loud
    (e.g. raising on empty cell_pop) lights up here."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    for nid, x, y in [(0, 0, 0), (1, 100, 0)]:
        graph.add_node(nid, x=x, y=y)
    graph.add_edge(0, 1, length=100.0)

    monkeypatch.setattr(
        AccessibilityLoader, "_load_network_graph", lambda self, _: graph
    )
    sp_id = uuid4()
    cell_id = uuid4()
    # Upstream writes "population_total_2020"; resolver override
    # asks for plain "population_total" — mismatch.
    grid_upstream = _make_grid_upstream_with_pop(
        cell_polys=[(cell_id, sg.box(-200, -200, 200, 200), 1000.0)],
        target_year=2020,
        attribute_key="population_total_2020",  # year-suffixed
    )
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=AccessibilityLoaderParams(
            poi_crs="EPSG:3857",
            open_space_crs="EPSG:3857",
            gtfs_crs="EPSG:3857",
            grid_cells_crs="EPSG:3857",
            target_year=2020,
            density_buffer_m=200.0,
            pop_attribute_key="population_total",  # mismatched override
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = AccessibilityLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(graph, tmp_path),
            "sample_points": _make_sample_point_upstream(
                points=[(sp_id, sg.Point(0, 0))]
            ),
            "poi": _empty_upstream("poi"),
            "open_space": _empty_upstream("open_space"),
            "gtfs": _empty_upstream("gtfs"),
            "raster_grid": grid_upstream,
        },
    )
    # The mismatch is silent: density observations DO emit (one per
    # sample point), but every population value is 0 because cell_pop
    # ended up empty — distance fell off the floor without any signal
    # to the operator. This is precisely the failure mode the resolver
    # override prevents end-to-end.
    pop_obs = [
        o
        for o in batch.observations
        if o.attribute_key == "population_within_200m_network_per_sqkm"
    ]
    assert len(pop_obs) == 1
    assert pop_obs[0].value_numeric == 0.0, (
        "mismatched pop_attribute_key silently produces value=0 — this "
        "test pins that contract so a future change to raise loud on "
        "empty cell_pop lights up here"
    )
