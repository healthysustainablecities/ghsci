"""Tier 2 — NetworkLoader graph-building pipeline.

Exercises the simplify / prune / project / geoparquet / sentinel
chain by monkeypatching ``_read_pbf_to_gdfs`` to return synthetic
nodes + edges GeoDataFrames. Pyrosm + a real PBF is reserved for
slice 4's contract test (which monkeypatches at the same seam to
keep the suite hermetic)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import geopandas as gpd
import pandas as pd
import pytest
import shapely.geometry as sg
import shapely.wkb
from pydantic import ValidationError

from ghsci.loaders.builtins.network import (
    NetworkExpectations,
    NetworkLoader,
    NetworkLoaderParams,
)
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext, RawAsset
from ghsci.storage.errors import ExpectationSuiteFailed
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)


def _net_params(**kw: Any) -> NetworkLoaderParams:
    """``NetworkLoaderParams`` for tests, injecting the now-required
    resolver-owned ``target_crs`` (set from the project ``metric_crs`` in
    production) so call sites only specify the knobs they exercise.

    Also defaults to the pyrosm reader and ``apply_osmnx_simplify=False``:
    the synthetic minimal fixtures here exercise the mocked PBF seam on raw
    topology, and ``simplify_graph`` would collapse them. Production defaults
    are asserted separately."""
    kw.setdefault("target_crs", "EPSG:3857")
    kw.setdefault("pbf_reader", "pyrosm")
    kw.setdefault("apply_osmnx_simplify", False)
    return NetworkLoaderParams(**kw)


def _node_row(osmid: int, lon: float, lat: float) -> dict[str, Any]:
    return {
        "osmid": osmid,
        "x": lon,
        "y": lat,
        "street_count": 1,
        "geometry": sg.Point(lon, lat),
    }


def _edge_row(
    u: int, v: int, length_m: float, coords: list[tuple[float, float]]
) -> dict[str, Any]:
    return {
        "u": u,
        "v": v,
        "key": 0,
        "osmid": [u * 1000 + v],
        "oneway": False,
        "highway": "footway",
        "length": length_m,
        "geometry": sg.LineString(coords),
    }


def _synthetic_walking_network() -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """A 4-node square (large component) + a disconnected 2-node
    fragment (small component). Used to exercise both retain_all=False
    (drops fragment) and connection_threshold (also drops fragment)."""
    corners = [
        (12.5000, 45.0000),
        (12.5010, 45.0000),
        (12.5010, 45.0010),
        (12.5000, 45.0010),
    ]
    nodes = [_node_row(i + 1, lon, lat) for i, (lon, lat) in enumerate(corners)]
    nodes.extend(
        [
            _node_row(5, 12.5050, 45.0050),  # disconnected fragment
            _node_row(6, 12.5051, 45.0050),
        ]
    )
    edges = [
        _edge_row(1, 2, 78.6, [corners[0], corners[1]]),
        _edge_row(2, 3, 111.3, [corners[1], corners[2]]),
        _edge_row(3, 4, 78.6, [corners[2], corners[3]]),
        _edge_row(4, 1, 111.3, [corners[3], corners[0]]),
        _edge_row(5, 6, 7.9, [(12.5050, 45.0050), (12.5051, 45.0050)]),
    ]
    nodes_df = gpd.GeoDataFrame(nodes, geometry="geometry", crs="EPSG:4326").set_index(
        "osmid"
    )
    edges_df = gpd.GeoDataFrame(edges, geometry="geometry", crs="EPSG:4326").set_index(
        ["u", "v", "key"]
    )
    return nodes_df, edges_df


def _make_ctx(*, work_dir: Path, params_dict: dict[str, Any]) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=work_dir / "raw",
        standardized_dir=work_dir / "std",
        work_dir=work_dir / "work",
        artifact_dir=work_dir / "artifacts",
        params=params_dict,
        started_at=datetime.now(UTC),
    )


def _make_region_upstream() -> tuple[LoaderRunResult, sg.Polygon]:
    """Synthesize a RegionLoader result with a single polygon AOI big
    enough to contain the synthetic walking network."""
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    aoi = sg.box(12.490, 44.990, 12.510, 45.010)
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
    return (
        LoaderRunResult(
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
        ),
        aoi,
    )


def _make_osm_upstream(pbf_path: Path) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    return LoaderRunResult(
        loader_cls=type("FakeOsm", (), {}),
        spec=LoaderSpec(
            provider="OpenStreetMap",
            integration_role="osm",
            transformation_steps=["raw_fetch"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={},
        raw_asset=RawAsset(
            path=pbf_path,
            content_sha256="0" * 64,
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
            original_name=pbf_path.name,
        ),
    )


# ---------------------------------------------------------------------
# Params validation.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_params_reject_removed_intersection_tolerance() -> None:
    # The destructive routing-graph consolidation was removed; the param is
    # gone and ``extra="forbid"`` rejects any stale config that still sets it.
    with pytest.raises(ValidationError):
        _net_params(feature_type_id=str(uuid4()), intersection_tolerance_m=10.0)


@pytest.mark.unit
def test_params_reject_zero_connection_threshold() -> None:
    with pytest.raises(ValidationError):
        _net_params(feature_type_id=str(uuid4()), connection_threshold=0)


@pytest.mark.unit
def test_params_accept_none_for_optional_pruning() -> None:
    p = _net_params(
        feature_type_id=str(uuid4()),
        connection_threshold=None,
    )
    assert p.connection_threshold is None


# ---------------------------------------------------------------------
# Graph build pipeline.
# ---------------------------------------------------------------------


@pytest.fixture
def patched_loader(monkeypatch: pytest.MonkeyPatch) -> NetworkLoader:
    """A NetworkLoader whose ``_read_pbf_to_gdfs`` returns the
    synthetic walking network — the rest of the pipeline (compose,
    prune, project, pickle, sentinel) runs unchanged."""
    loader = NetworkLoader()

    def _fake_read(
        self: NetworkLoader, **_: Any
    ) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
        return _synthetic_walking_network()

    monkeypatch.setattr(NetworkLoader, "_read_pbf_to_gdfs", _fake_read)
    return loader


@pytest.mark.unit
def test_retain_all_false_drops_disconnected_fragment(
    tmp_path: Path, patched_loader: NetworkLoader
) -> None:
    """The synthetic fixture has 6 nodes (4-node main square +
    2-node fragment). retain_all=False keeps only the largest
    weakly-connected component → 4 nodes."""
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()

    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            retain_all=False,
        ).model_dump(),
    )
    batch = patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    [sentinel] = batch.features
    assert sentinel.attributes_json["n_nodes"] == 4
    assert sentinel.attributes_json["n_edges"] == 4


@pytest.mark.unit
def test_retain_all_true_keeps_disconnected_fragment(
    tmp_path: Path, patched_loader: NetworkLoader
) -> None:
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()

    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            retain_all=True,
        ).model_dump(),
    )
    batch = patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    [sentinel] = batch.features
    assert sentinel.attributes_json["n_nodes"] == 6
    assert sentinel.attributes_json["n_edges"] == 5


@pytest.mark.unit
def test_connection_threshold_drops_small_components(
    tmp_path: Path, patched_loader: NetworkLoader
) -> None:
    """retain_all=True keeps the 6-node graph; connection_threshold=3
    then drops the 2-node fragment (only the 4-node component
    survives the >=3 filter)."""
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()

    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            retain_all=True,
            connection_threshold=3,
        ).model_dump(),
    )
    batch = patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    [sentinel] = batch.features
    assert sentinel.attributes_json["n_nodes"] == 4
    assert sentinel.attributes_json["n_edges"] == 4


@pytest.mark.unit
def test_persisted_network_geoparquet_is_loadable_and_carries_expected_topology(
    tmp_path: Path, patched_loader: NetworkLoader
) -> None:
    import json

    import pyarrow.parquet as pq

    from ghsci.loaders.builtins._network_result import load_network_graph

    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()

    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            retain_all=False,
        ).model_dump(),
    )
    batch = patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    [sentinel] = batch.features

    nodes_path = Path(sentinel.attributes_json["nodes_path"])
    edges_path = Path(sentinel.attributes_json["edges_path"])
    assert nodes_path.is_file()
    assert edges_path.is_file()

    # GeoParquet 1.1's schema-level `geo` metadata is authoritative. Reading a
    # registered GeoArrow extension consumes the field-level extension keys into the
    # logical Arrow type, so field.metadata is intentionally order-dependent.
    node_geo = json.loads(pq.read_schema(nodes_path).metadata[b"geo"])
    edge_geo = json.loads(pq.read_schema(edges_path).metadata[b"geo"])
    assert node_geo["columns"]["geometry"]["encoding"] == "point"
    assert edge_geo["columns"]["geometry"]["encoding"] == "linestring"

    # Rebuild the osmnx graph from the two parquet files and assert the
    # same topology checks as the prior pickled-graph artifact.
    result = LoaderRunResult(
        loader_cls=type("FakeNet", (), {}),
        spec=patched_loader.__loader_spec__,  # type: ignore[attr-defined]
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": [sentinel]},
    )
    graph = load_network_graph(result)
    assert graph.number_of_nodes() == 4
    assert graph.number_of_edges() == 4
    # After project_graph, the graph CRS is the target metric CRS.
    assert graph.graph["crs"] == "EPSG:3857"


@pytest.mark.unit
def test_sentinel_attributes_json_carries_full_provenance(
    tmp_path: Path, patched_loader: NetworkLoader
) -> None:
    """Slice-7 accessibility kernels rely on the sentinel's
    attributes_json to reconstitute how the graph was built without
    re-running NetworkLoader. Every knob lands in the JSON."""
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()

    # apply_osmnx_simplify=False here because the synthetic 4-node-square
    # fixture's nodes have only 2 incident edges (they're "bends", not
    # intersections), which simplify_graph would collapse. The provenance
    # contract being tested is that whatever the operator passed lands
    # verbatim in attributes_json.
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            profile="walking",
            retain_all=True,
            connection_threshold=2,
            target_crs="EPSG:3857",
            apply_osmnx_simplify=False,
        ).model_dump(),
    )
    batch = patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    [sentinel] = batch.features
    attrs = sentinel.attributes_json
    assert attrs["profile"] == "walking"
    assert attrs["retain_all"] is True
    assert attrs["connection_threshold"] == 2
    assert attrs["target_crs"] == "EPSG:3857"
    assert attrs["apply_osmnx_simplify"] is False
    assert attrs["artifact_format"] == "geoparquet"
    assert Path(attrs["nodes_path"]).is_file()
    assert Path(attrs["edges_path"]).is_file()


@pytest.mark.unit
def test_missing_raw_asset_raises_clear_error(
    tmp_path: Path, patched_loader: NetworkLoader
) -> None:
    """Defense-in-depth: if upstream OsmLoader didn't propagate a
    raw_asset (runner contract bug), surface a clear error pointing
    at the broken contract instead of crashing later in pyrosm."""
    region_upstream, _ = _make_region_upstream()
    from ghsci.loaders.decorator import LoaderSpec

    broken_osm = LoaderRunResult(
        loader_cls=type("BrokenOsm", (), {}),
        spec=LoaderSpec(
            provider="OpenStreetMap",
            integration_role="osm",
            transformation_steps=["raw_fetch"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={},
        # raw_asset deliberately omitted.
    )
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(feature_type_id=str(uuid4())).model_dump(),
    )
    with pytest.raises(ValueError, match="raw_asset"):
        patched_loader.derive(ctx, {"region": region_upstream, "osm": broken_osm})


@pytest.mark.unit
def test_missing_pbf_file_raises_clear_error(
    tmp_path: Path, patched_loader: NetworkLoader
) -> None:
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "definitely_not_there.pbf")
    # Note: we deliberately do NOT touch the path.

    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(feature_type_id=str(uuid4())).model_dump(),
    )
    with pytest.raises(FileNotFoundError, match="raw PBF"):
        patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})


@pytest.mark.unit
def test_empty_graph_fires_expectation_suite_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A graph with zero nodes/edges (e.g. AOI doesn't intersect any
    streets) MUST fail loud with ExpectationSuiteFailed and a
    structured error_code, not silently land an empty pickle."""

    def _empty_read(
        self: NetworkLoader, **_: Any
    ) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
        empty_nodes = gpd.GeoDataFrame(
            pd.DataFrame(columns=["osmid", "x", "y", "geometry", "street_count"]),
            geometry="geometry",
            crs="EPSG:4326",
        ).set_index("osmid")
        empty_edges = gpd.GeoDataFrame(
            pd.DataFrame(columns=["u", "v", "key", "osmid", "geometry", "length"]),
            geometry="geometry",
            crs="EPSG:4326",
        ).set_index(["u", "v", "key"])
        return empty_nodes, empty_edges

    monkeypatch.setattr(NetworkLoader, "_read_pbf_to_gdfs", _empty_read)
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(feature_type_id=str(uuid4())).model_dump(),
    )
    with pytest.raises(ExpectationSuiteFailed) as exc:
        NetworkLoader().derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    assert exc.value.context["error_code"] == "value_out_of_range"
    assert exc.value.context["n_nodes"] == 0


@pytest.mark.unit
def test_expectations_defaults_match_legacy_intent() -> None:
    e = NetworkExpectations()
    assert e.expected_min_features == 1
    assert e.expected_min_nodes >= 1
    assert e.expected_min_edges >= 1


@pytest.mark.unit
def test_gate_reads_expectation_floors_from_loader_spec(
    tmp_path: Path, patched_loader: NetworkLoader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pre-persist gate reads ``expected_min_nodes``/``expected_min_edges``
    off the spec's expectation set, so an override actually takes effect: the
    synthetic network yields 4 nodes / 4 edges, which passes the default 1/1
    floor but must fail a 10/10 override."""

    class StrictNetworkExpectations(NetworkExpectations):
        expected_min_nodes: int = 10
        expected_min_edges: int = 10

    spec = NetworkLoader.__loader_spec__  # type: ignore[attr-defined]
    strict_spec = spec.model_copy(update={"expectation_set": StrictNetworkExpectations})
    monkeypatch.setattr(NetworkLoader, "__loader_spec__", strict_spec)

    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()), retain_all=False
        ).model_dump(),
    )
    with pytest.raises(ExpectationSuiteFailed) as exc:
        patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    assert exc.value.context["n_nodes"] == 4
    assert exc.value.context["expected_min_nodes"] == 10
    assert exc.value.context["expected_min_edges"] == 10
    # No usable graph artifact landed — the gate fires inside the cached build,
    # so get_or_build tears the staging dir down and never promotes a landing.
    assert list((tmp_path / "artifacts").rglob("*.parquet")) == []
    assert list((tmp_path / "artifacts").rglob("meta.json")) == []


@pytest.mark.unit
def test_expectations_fall_back_to_defaults_without_expectation_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate keeps its 1/1 defaults when the spec carries no
    expectation_set (or the class is undecorated)."""
    spec = NetworkLoader.__loader_spec__  # type: ignore[attr-defined]
    bare_spec = spec.model_copy(update={"expectation_set": None})
    monkeypatch.setattr(NetworkLoader, "__loader_spec__", bare_spec)
    e = NetworkLoader._expectations()
    assert e.expected_min_nodes == 1 and e.expected_min_edges == 1


@pytest.mark.unit
def test_apply_osmnx_simplify_default_is_true() -> None:
    """Default collapses degree-2 chain nodes into edge geometry —
    the standard routable representation (intersection nodes joined
    by polyline edges). Operators opt out only for raw-topology needs.

    Constructs ``NetworkLoaderParams`` directly (not via ``_net_params``,
    which injects ``False`` for the synthetic fixtures) to assert the real
    production default."""
    p = NetworkLoaderParams(feature_type_id=str(uuid4()), target_crs="EPSG:3857")
    assert p.apply_osmnx_simplify is True


@pytest.mark.unit
def test_prepare_for_osmnx_assigns_unique_parallel_edge_keys() -> None:
    nodes = gpd.GeoDataFrame(
        [
            {"id": 1, "lon": 7.0, "lat": 45.0, "geometry": sg.Point(7.0, 45.0)},
            {"id": 2, "lon": 7.1, "lat": 45.1, "geometry": sg.Point(7.1, 45.1)},
        ],
        geometry="geometry",
        crs="EPSG:4326",
    )
    edges = gpd.GeoDataFrame(
        [
            {
                "u": 1,
                "v": 2,
                "osmid": 10,
                "length": 10.0,
                "geometry": sg.LineString([(7.0, 45.0), (7.1, 45.1)]),
            },
            {
                "u": 1,
                "v": 2,
                "osmid": 11,
                "length": 11.0,
                "geometry": sg.LineString([(7.0, 45.0), (7.05, 45.08), (7.1, 45.1)]),
            },
        ],
        geometry="geometry",
        crs="EPSG:4326",
    )

    _nodes, prepared_edges = NetworkLoader._prepare_for_osmnx(nodes, edges)

    assert prepared_edges.index.names == ["u", "v", "key"]
    assert prepared_edges.index.is_unique
    assert list(prepared_edges.index.get_level_values("key")) == [0, 1]


@pytest.mark.unit
def test_apply_osmnx_simplify_true_invokes_simplify_graph(
    tmp_path: Path,
    patched_loader: NetworkLoader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate is wired: setting ``apply_osmnx_simplify=True`` calls
    ``osmnx.simplify_graph`` exactly once during graph construction.
    The synthetic 4-node square has no degree-2 chain to collapse,
    so node count is unchanged — the test asserts the call happened,
    not the topology shape (covered by parity tests)."""
    import osmnx as ox

    call_count = {"n": 0}
    real_simplify = ox.simplify_graph

    def _spy(graph, *args, **kwargs):  # type: ignore[no-untyped-def]
        call_count["n"] += 1
        return real_simplify(graph, *args, **kwargs)

    monkeypatch.setattr(ox, "simplify_graph", _spy)

    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()

    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            apply_osmnx_simplify=True,
        ).model_dump(),
    )
    patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    assert call_count["n"] == 1


@pytest.mark.unit
def test_apply_osmnx_simplify_false_skips_simplify_graph(
    tmp_path: Path,
    patched_loader: NetworkLoader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate is wired the other way: with ``apply_osmnx_simplify=False``
    the simplify call is skipped."""
    import osmnx as ox

    called = {"n": 0}

    def _spy(*args, **kwargs):  # type: ignore[no-untyped-def]
        called["n"] += 1
        return ox.simplify_graph(*args, **kwargs)

    monkeypatch.setattr(ox, "simplify_graph", _spy)

    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()

    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            apply_osmnx_simplify=False,
        ).model_dump(),
    )
    patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    assert called["n"] == 0


def _overpass_synthetic_graph() -> Any:
    """Minimal osmnx-compatible graph a fake ``graph_from_polygon`` returns:
    2 connected nodes with x/y attrs (project_graph needs them) in 4326."""
    import networkx as nx

    g = nx.MultiDiGraph(crs="EPSG:4326")
    g.add_node(1, x=12.500, y=45.000)
    g.add_node(2, x=12.501, y=45.000)
    g.add_edge(1, 2, 0, length=78.6)
    return g


@pytest.mark.unit
@pytest.mark.parametrize("simplify_flag", [True, False])
def test_overpass_reader_simplifies_inside_graph_from_polygon(
    monkeypatch: pytest.MonkeyPatch,
    simplify_flag: bool,
) -> None:
    """Legacy graph-parity regression (osmnx simplify ordering).

    The overpass path must pass ``apply_osmnx_simplify`` INTO
    ``ox.graph_from_polygon`` — osmnx simplifies the +500 m-buffered
    download and then truncates WITHOUT re-simplifying, deliberately
    retaining boundary degree-2 nodes. It must NEVER run the external
    ``ox.simplify_graph`` afterwards: post-truncation simplify collapses
    those boundary nodes and breaks node/edge parity with legacy v0."""
    import osmnx as ox

    captured: dict[str, Any] = {}

    def fake_graph_from_polygon(polygon: Any, **kwargs: Any) -> Any:
        captured.update(kwargs)
        return _overpass_synthetic_graph()

    external_simplify_calls = {"n": 0}

    def _spy(*args: Any, **kwargs: Any) -> Any:
        external_simplify_calls["n"] += 1
        return args[0]

    monkeypatch.setattr(ox, "graph_from_polygon", fake_graph_from_polygon)
    monkeypatch.setattr(ox, "simplify_graph", _spy)

    graph = NetworkLoader()._build_graph(
        pbf_path=None,
        region_polygon=sg.box(12.490, 44.990, 12.510, 45.010),
        params=_net_params(
            feature_type_id=str(uuid4()),
            pbf_reader="overpass",
            apply_osmnx_simplify=simplify_flag,
        ),
        target_crs="EPSG:3857",
    )

    assert captured["simplify"] is simplify_flag
    assert external_simplify_calls["n"] == 0
    assert graph.number_of_nodes() == 2


@pytest.mark.unit
@pytest.mark.parametrize(
    ("osmnx_cache_dir", "expect_use_cache"),
    [(Path("/managed/cache/osmnx"), True), (None, False)],
)
def test_overpass_osmnx_cache_honours_kill_switch_and_restores(
    monkeypatch: pytest.MonkeyPatch,
    osmnx_cache_dir: Path | None,
    expect_use_cache: bool,
) -> None:
    """A managed cache dir points osmnx at ``cache.dir/osmnx`` (persistent caching
    on); ``None`` (no managed root / ``cache.enabled=False``) turns caching OFF
    WITHOUT overriding ``cache_folder``. ``ox.settings`` is restored either way."""
    import osmnx as ox

    seen: dict[str, Any] = {}

    def fake_graph_from_polygon(polygon: Any, **kwargs: Any) -> Any:
        seen["cache_folder"] = ox.settings.cache_folder
        seen["use_cache"] = ox.settings.use_cache
        return _overpass_synthetic_graph()

    monkeypatch.setattr(ox, "graph_from_polygon", fake_graph_from_polygon)
    before_folder = ox.settings.cache_folder
    before_use = ox.settings.use_cache

    NetworkLoader()._build_graph(
        pbf_path=None,
        region_polygon=sg.box(12.490, 44.990, 12.510, 45.010),
        params=_net_params(
            feature_type_id=str(uuid4()),
            pbf_reader="overpass",
            apply_osmnx_simplify=False,
        ),
        target_crs="EPSG:3857",
        osmnx_cache_dir=osmnx_cache_dir,
    )

    assert seen["use_cache"] is expect_use_cache
    if osmnx_cache_dir is not None:
        assert seen["cache_folder"] == str(osmnx_cache_dir)
    else:
        assert seen["cache_folder"] == before_folder  # not overridden when disabled
    # Process-global settings restored after the call.
    assert ox.settings.cache_folder == before_folder
    assert ox.settings.use_cache == before_use


@pytest.mark.unit
def test_derive_never_consolidates_intersections(
    tmp_path: Path,
    patched_loader: NetworkLoader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression — the street-network "starburst" hub.

    The routing graph must NEVER be rebuilt by
    ``osmnx.consolidate_intersections(rebuild_graph=True)``: on a dense
    unsimplified graph the tolerance chain-merges a cluster of intersections
    into one super-node and draws straight radial connectors out to every
    neighbour (the hub artifact on the map; routing topology corrupted too).
    Intersection *density* is counted non-destructively in AccessibilityLoader
    (``rebuild_graph=False``), so NetworkLoader has no reason to call it at
    all — assert it doesn't, for any params, and that the corruption band-aid
    it once required is gone."""
    import osmnx as ox

    calls = {"n": 0}
    real_consolidate = ox.consolidate_intersections

    def _spy(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        return real_consolidate(*args, **kwargs)

    monkeypatch.setattr(ox, "consolidate_intersections", _spy)

    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()

    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(feature_type_id=str(uuid4())).model_dump(),
    )
    patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})

    assert calls["n"] == 0
    # The consolidate-corruption repair band-aid was removed with the call.
    assert not hasattr(NetworkLoader, "_repair_consolidated_edges")


@pytest.mark.unit
def test_region_record_ref_custom_value_is_resolved(
    tmp_path: Path, patched_loader: NetworkLoader
) -> None:
    """Setting a non-default ``region_record_ref`` makes derive
    pick the matching upstream feature. Catches: a regression that
    silently uses the first feature regardless of the configured
    record_ref (a pre-Codex-M6 bug)."""
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    aoi = sg.box(12.490, 44.990, 12.510, 45.010)
    feat = FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="region",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(aoi).hex().upper(),
        name=None,
        source_record_ref="metro_region",
        attributes_json={},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )
    region_upstream = LoaderRunResult(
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
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            region_record_ref="metro_region",
        ).model_dump(),
    )
    batch = patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    assert len(batch.features) == 1


@pytest.mark.unit
def test_region_record_ref_mismatch_raises_clear_error(
    tmp_path: Path, patched_loader: NetworkLoader
) -> None:
    """If ``region_record_ref`` doesn't match any upstream region,
    derive raises a clear ValueError naming both the configured
    ref and the available refs."""
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            region_record_ref="nonexistent_region",
        ).model_dump(),
    )
    with pytest.raises(ValueError, match="nonexistent_region"):
        patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})


@pytest.mark.unit
def test_read_overpass_serializes_settings_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``ox.settings.overpass_settings`` is process-global: the
    mutate → query → restore sequence must run under
    ``_OVERPASS_SETTINGS_LOCK`` (same discipline as ``_PYROSM_CONF_LOCK``)
    so a concurrent run can't observe a transient ``[date:...]`` pin, and
    the snapshot must be restored afterwards."""
    import networkx as nx
    import osmnx as ox

    from ghsci.loaders.builtins import network as network_module

    seen: dict[str, Any] = {}

    def fake_graph_from_polygon(polygon: Any, **kwargs: Any) -> nx.MultiDiGraph:
        seen["locked"] = network_module._OVERPASS_SETTINGS_LOCK.locked()
        seen["settings"] = ox.settings.overpass_settings
        return nx.MultiDiGraph(crs="EPSG:4326")

    monkeypatch.setattr(ox, "graph_from_polygon", fake_graph_from_polygon)
    saved = ox.settings.overpass_settings

    NetworkLoader()._read_overpass_to_graph(
        region_polygon=sg.box(12.49, 44.99, 12.51, 45.01),
        osmnx_network_type="walk",
        custom_filter=None,
        retain_all=False,
        overpass_date="2023-01-01",
        simplify=True,
    )
    assert seen["locked"] is True
    assert '[date:"2023-01-01"]' in seen["settings"]
    # The pin must keep osmnx's substitution placeholders (legacy _03 does):
    # {timeout} — attic queries are slow, no hardcoded short timeout — and
    # {maxsize} for the server memory hint.
    assert "[timeout:{timeout}]" in seen["settings"]
    assert seen["settings"].endswith("{maxsize}")
    assert ox.settings.overpass_settings == saved  # snapshot restored
    assert not network_module._OVERPASS_SETTINGS_LOCK.locked()  # released


@pytest.mark.unit
def test_reproject_edge_geoms_handles_mixed_crs_state() -> None:
    """osmnx.project_graph can leave edges MIXED — some already rebuilt in dst_crs
    from the projected nodes, some still in src_crs (4326). A single-sample heuristic
    double-projects the already-projected ones (metres treated as degrees → inf), the
    real cause of the disconnected Turin network. Per-edge detection must leave BOTH
    finite and in projected space."""
    import math

    import networkx as nx

    g = nx.MultiDiGraph(crs="EPSG:4326")
    # Still in EPSG:4326 (Turin lon/lat) — must be reprojected.
    g.add_edge(1, 2, 0, geometry=sg.LineString([(7.66, 45.06), (7.67, 45.07)]))
    # ALREADY in EPSG:32632 (Turin metres ~396 k) — must be left untouched; the old
    # single-sample code would re-project this and overflow it to inf.
    g.add_edge(
        2,
        3,
        0,
        geometry=sg.LineString([(396_000.0, 4_990_000.0), (397_000.0, 4_991_000.0)]),
    )

    NetworkLoader._reproject_edge_geoms(g, src_crs="EPSG:4326", dst_crs="EPSG:32632")

    for _u, _v, data in g.edges(data=True):
        for x, y in data["geometry"].coords:
            assert math.isfinite(x) and math.isfinite(y), f"non-finite coord {x},{y}"
            # Both edges end up in projected (metric) space — |easting| ≫ 180.
            assert abs(x) > 180
