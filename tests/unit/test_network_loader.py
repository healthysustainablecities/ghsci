"""Tier 2 — NetworkLoader graph-building pipeline.

Exercises persistence, expectations, caching, and sentinel contracts with a
synthetic canonical OSMnx graph. Real PBF extraction has focused tests in
``test_osm_network_extract.py``."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import geopandas as gpd
import pytest
import shapely.geometry as sg
import shapely.wkb
from pydantic import ValidationError

from ghsci._hashing import sha256_file
from ghsci.loaders.builtins.network import (
    NetworkExpectations,
    NetworkLoader,
    NetworkLoaderParams,
    _network_artifact_key,
    _network_pbf_from_upstream,
)
from ghsci.loaders.builtins.network_profiles import resolve_profile
from ghsci.loaders.builtins.osm_assets import PreparedOsmAsset
from ghsci.loaders.builtins.osm_network_extract import NetworkExtractionManifest
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    LoaderContext,
    RawAsset,
    StandardizedAsset,
)
from ghsci.storage.errors import ExpectationSuiteFailed
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)

# The UTM zone of the synthetic AOI (12.5°E, 45°N). Web Mercator, which these tests
# used, measures that latitude 1.41 times too long and is refused as a metric CRS.
_TARGET_CRS = "EPSG:32633"


def _net_params(**kw: Any) -> NetworkLoaderParams:
    """``NetworkLoaderParams`` for tests, injecting the now-required
    resolver-owned ``target_crs`` (set from the project ``metric_crs`` in
    production) so call sites only specify the knobs they exercise.

    The synthetic minimal fixtures use raw topology; production defaults are
    asserted separately."""
    kw.setdefault("target_crs", _TARGET_CRS)
    kw.setdefault("apply_osmnx_simplify", False)
    kw.setdefault("builder_backend", "legacy_osmnx_xml")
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


def _make_ctx(
    *,
    work_dir: Path,
    params_dict: dict[str, Any],
    cache_dir: Path | None = None,
    cache_catalog_path: Path | None = None,
) -> LoaderContext:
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
        cache_dir=cache_dir,
        cache_catalog_path=cache_catalog_path,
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


def _make_osm_upstream(
    pbf_path: Path, *, prepared_exists: bool = True
) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    pbf_path.parent.mkdir(parents=True, exist_ok=True)
    if prepared_exists:
        pbf_path.touch()
    content_sha256 = sha256_file(pbf_path) if prepared_exists else "0" * 64
    source_id = DataSourceId(uuid4())
    ingestion_run_id = IngestionRunId(uuid4())
    prepared = PreparedOsmAsset(
        path=pbf_path,
        content_sha256=content_sha256,
        raw_content_sha256=content_sha256,
        requested_bounds=None,
        source_bounds=None,
        source_replication_timestamp=None,
        extractor_version="test",
        completeness_strategy="source_passthrough",
        input_bytes=pbf_path.stat().st_size if prepared_exists else 0,
        output_bytes=pbf_path.stat().st_size if prepared_exists else 0,
        seeded_nodes=None,
    )
    standardized = StandardizedAsset(
        path=pbf_path.with_suffix(".parquet"),
        contract="vector_v1",
        source_id=source_id,
        ingestion_run_id=ingestion_run_id,
        metadata_json={"prepared_osm": prepared.model_dump(mode="json")},
    )
    return LoaderRunResult(
        loader_cls=type("FakeOsm", (), {}),
        spec=LoaderSpec(
            provider="OpenStreetMap",
            integration_role="osm",
            transformation_steps=["raw_fetch"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={},
        raw_asset=RawAsset(
            path=pbf_path,
            content_sha256=content_sha256,
            source_id=source_id,
            ingestion_run_id=ingestion_run_id,
            original_name=pbf_path.name,
        ),
        standardized_asset=standardized,
    )


def _make_prepared_osm_upstream(
    tmp_path: Path,
    *,
    requested_bounds: tuple[float, float, float, float] = (12.0, 44.0, 13.0, 46.0),
) -> tuple[LoaderRunResult, PreparedOsmAsset]:
    raw_path = tmp_path / "raw.osm.pbf"
    prepared_path = tmp_path / "prepared.osm.pbf"
    raw_path.write_bytes(b"raw-source")
    prepared_path.write_bytes(b"prepared-source")
    raw_sha = sha256_file(raw_path)
    prepared = PreparedOsmAsset(
        path=prepared_path,
        content_sha256=sha256_file(prepared_path),
        raw_content_sha256=raw_sha,
        requested_bounds=requested_bounds,
        source_bounds=(10.0, 40.0, 15.0, 50.0),
        source_replication_timestamp="2026-08-06T00:00:00Z",
        extractor_version="test",
        completeness_strategy="consumer_scoped_complete_ways_geometry_relations",
        input_bytes=raw_path.stat().st_size,
        output_bytes=prepared_path.stat().st_size,
        seeded_nodes=10,
    )
    result = _make_osm_upstream(raw_path)
    assert result.raw_asset is not None
    raw_asset = result.raw_asset.model_copy(update={"content_sha256": raw_sha})
    standardized = StandardizedAsset(
        path=tmp_path / "osm.parquet",
        contract="vector_v1",
        source_id=raw_asset.source_id,
        ingestion_run_id=raw_asset.ingestion_run_id,
        metadata_json={"prepared_osm": prepared.model_dump(mode="json")},
    )
    return (
        result.model_copy(
            update={
                "raw_asset": raw_asset,
                "standardized_asset": standardized,
            }
        ),
        prepared,
    )


@pytest.mark.unit
def test_network_resolves_validated_prepared_pbf(tmp_path: Path) -> None:
    upstream, prepared = _make_prepared_osm_upstream(tmp_path)
    resolved, metadata = _network_pbf_from_upstream(
        upstream,
        raw_sha256=upstream.raw_asset.content_sha256,
        required_bounds=(12.1, 44.1, 12.9, 45.9),
    )
    assert resolved == prepared
    assert metadata is not None
    assert metadata.bounds == prepared.requested_bounds


@pytest.mark.unit
def test_network_requires_prepared_pbf_contract(tmp_path: Path) -> None:
    upstream = _make_osm_upstream(tmp_path / "raw.osm.pbf")
    assert upstream.standardized_asset is not None
    without_contract = upstream.model_copy(
        update={
            "standardized_asset": upstream.standardized_asset.model_copy(
                update={"metadata_json": {}}
            )
        }
    )
    with pytest.raises(ValueError, match="missing required 'prepared_osm'"):
        _network_pbf_from_upstream(
            without_contract,
            raw_sha256=without_contract.raw_asset.content_sha256,
            required_bounds=(12.1, 44.1, 12.9, 45.9),
        )


@pytest.mark.unit
def test_network_rejects_corrupt_prepared_pbf_without_raw_fallback(
    tmp_path: Path,
) -> None:
    upstream, prepared = _make_prepared_osm_upstream(tmp_path)
    prepared.path.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Prepared OSM artifact is invalid"):
        _network_pbf_from_upstream(
            upstream,
            raw_sha256=upstream.raw_asset.content_sha256,
            required_bounds=(12.1, 44.1, 12.9, 45.9),
        )


@pytest.mark.unit
def test_network_rejects_prepared_pbf_with_insufficient_coverage(
    tmp_path: Path,
) -> None:
    upstream, _ = _make_prepared_osm_upstream(
        tmp_path, requested_bounds=(12.2, 44.2, 12.8, 45.8)
    )
    with pytest.raises(ValueError, match="does not cover"):
        _network_pbf_from_upstream(
            upstream,
            raw_sha256=upstream.raw_asset.content_sha256,
            required_bounds=(12.1, 44.1, 12.9, 45.9),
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
    """A NetworkLoader whose expensive PBF build returns a synthetic graph."""
    loader = NetworkLoader()

    def _fake_build(
        self: NetworkLoader, *, params: NetworkLoaderParams, target_crs: str, **_: Any
    ) -> tuple[Any, NetworkExtractionManifest]:
        import networkx as nx
        import osmnx as ox

        nodes, edges = _synthetic_walking_network()
        graph = ox.graph_from_gdfs(nodes, edges)
        if not params.retain_all:
            largest = max(nx.weakly_connected_components(graph), key=len)
            graph = graph.subgraph(largest).copy()
        if params.connection_threshold is not None:
            kept: set[Any] = set()
            for component in nx.weakly_connected_components(graph):
                if len(component) >= params.connection_threshold:
                    kept.update(component)
            graph = graph.subgraph(kept).copy()
        graph = ox.project_graph(graph, to_crs=target_crs)
        manifest = NetworkExtractionManifest(
            extractor_version="test",
            filter_version="test",
            filter_sha256="0" * 64,
            source_bounds=(12.0, 44.0, 13.0, 46.0),
            source_replication_timestamp=None,
            required_bounds=(12.0, 44.0, 13.0, 46.0),
            seeded_nodes=6,
            selected_nodes=6,
            selected_ways=5,
            source_bytes=1,
            source_passes=3,
            xml_bytes=1,
        )
        return graph, manifest

    monkeypatch.setattr(NetworkLoader, "_build_graph", _fake_build)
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

    from ghsci.loaders.builtins._network_result import load_network_tables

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
    tables = load_network_tables(result)
    assert len(tables.nodes) == 4
    assert len(tables.edges) == 4
    # After project_graph, the artifact is in the target metric CRS.
    assert tables.target_crs == _TARGET_CRS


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
            target_crs=_TARGET_CRS,
            apply_osmnx_simplify=False,
        ).model_dump(),
    )
    batch = patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    [sentinel] = batch.features
    attrs = sentinel.attributes_json
    assert attrs["profile"] == "walking"
    assert attrs["retain_all"] is True
    assert attrs["connection_threshold"] == 2
    assert attrs["target_crs"] == _TARGET_CRS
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
    at the broken contract instead of crashing later in graph construction."""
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
def test_missing_prepared_pbf_file_raises_clear_error(
    tmp_path: Path, patched_loader: NetworkLoader
) -> None:
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(
        tmp_path / "definitely_not_there.pbf", prepared_exists=False
    )

    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(feature_type_id=str(uuid4())).model_dump(),
    )
    with pytest.raises(ExpectationSuiteFailed) as exc:
        patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    assert exc.value.context["error_code"] == "osm_prepared_artifact_invalid"


@pytest.mark.unit
def test_empty_graph_fires_expectation_suite_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A graph with zero nodes/edges (e.g. AOI doesn't intersect any
    streets) MUST fail loud with ExpectationSuiteFailed and a
    structured error_code, not silently land an empty pickle."""

    def _empty_build(self: NetworkLoader, **_: Any) -> tuple[Any, Any]:
        import networkx as nx

        return nx.MultiDiGraph(crs=_TARGET_CRS), None

    monkeypatch.setattr(NetworkLoader, "_build_graph", _empty_build)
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
    p = NetworkLoaderParams(feature_type_id=str(uuid4()), target_crs=_TARGET_CRS)
    assert p.apply_osmnx_simplify is True


@pytest.mark.unit
def test_network_builder_default_is_certified_columnar() -> None:
    params = NetworkLoaderParams(feature_type_id=str(uuid4()), target_crs=_TARGET_CRS)
    assert params.builder_backend == "columnar_v1"
    assert params.fallback_to_legacy_on_compatibility_error is False


@pytest.mark.unit
def test_network_cache_key_excludes_project_plumbing() -> None:
    profile = resolve_profile("ghsci_pedestrian")
    region = sg.box(12.0, 44.0, 13.0, 45.0)
    guard = region.buffer(0.1)
    first = NetworkLoaderParams(
        feature_type_id=str(uuid4()),
        region_record_ref="region-a",
        target_crs="EPSG:32633",
    )
    second = first.model_copy(
        update={"feature_type_id": str(uuid4()), "region_record_ref": "region-b"}
    )
    first_key, first_manifest = _network_artifact_key(
        input_pbf_sha256="a" * 64,
        region_polygon=region,
        guarded_polygon=guard,
        target_crs="EPSG:32633",
        params=first,
        profile=profile,
        osmnx_version="2.1.1",
    )
    second_key, second_manifest = _network_artifact_key(
        input_pbf_sha256="a" * 64,
        region_polygon=region,
        guarded_polygon=guard,
        target_crs="EPSG:32633",
        params=second,
        profile=profile,
        osmnx_version="2.1.1",
    )
    assert first_key == second_key
    assert first_manifest == second_manifest
    changed, _ = _network_artifact_key(
        input_pbf_sha256="b" * 64,
        region_polygon=region,
        guarded_polygon=guard,
        target_crs="EPSG:32633",
        params=first,
        profile=profile,
        osmnx_version="2.1.1",
    )
    assert changed != first_key
    legacy_key, _ = _network_artifact_key(
        input_pbf_sha256="a" * 64,
        region_polygon=region,
        guarded_polygon=guard,
        target_crs="EPSG:32633",
        params=first.model_copy(update={"builder_backend": "legacy_osmnx_xml"}),
        profile=profile,
        osmnx_version="2.1.1",
    )
    assert legacy_key != first_key


@pytest.mark.unit
def test_legacy_cache_identity_does_not_require_columnar_packages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "ghsci.loaders.builtins.network._installed_version",
        lambda distribution: (
            pytest.fail(f"legacy cache identity inspected {distribution}")
            if distribution in {"duckdb", "pyrosm"}
            else "test-version"
        ),
    )
    region = sg.box(12.0, 44.0, 13.0, 45.0)
    key, manifest = _network_artifact_key(
        input_pbf_sha256="a" * 64,
        region_polygon=region,
        guarded_polygon=region.buffer(0.1),
        target_crs="EPSG:32633",
        params=NetworkLoaderParams(
            feature_type_id=str(uuid4()),
            target_crs="EPSG:32633",
            builder_backend="legacy_osmnx_xml",
        ),
        profile=resolve_profile("ghsci_pedestrian"),
        osmnx_version="2.1.1",
    )
    assert len(key) == 64
    assert manifest["duckdb_version"] is None
    assert manifest["pyrosm_version"] is None


def _synthetic_columnar_result():
    from ghsci.spatial.columnar_network import (
        ColumnarNetworkResult,
        NetworkStageCount,
    )
    from ghsci.storage.interfaces.osm_network import OsmNetworkReadStats

    nodes, edges = _synthetic_walking_network()
    nodes = nodes.reset_index().to_crs(_TARGET_CRS)
    nodes["x"] = nodes.geometry.x
    nodes["y"] = nodes.geometry.y
    nodes = nodes[["osmid", "x", "y", "street_count", "geometry"]]
    edges = edges.reset_index()[["u", "v", "key", "length", "geometry"]].to_crs(
        _TARGET_CRS
    )
    counts = NetworkStageCount(nodes=len(nodes), edges=len(edges))
    return ColumnarNetworkResult(
        nodes=nodes,
        edges=edges,
        read_stats=OsmNetworkReadStats(20, 5, 6, 6, 5, 5, spill_bytes=128),
        stage_counts={"final_component": counts},
        stage_seconds={"pbf_read": 0.2, "project": 0.1, "total": 0.3},
        peak_rss_bytes=1024,
    )


@pytest.mark.unit
def test_columnar_backend_writes_contract_and_telemetry(
    tmp_path: Path,
    patched_loader: NetworkLoader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ghsci.performance import TaskPerformanceRecorder, bind_task_performance

    result = _synthetic_columnar_result()
    monkeypatch.setattr(NetworkLoader, "_build_columnar", lambda self, **kwargs: result)
    monkeypatch.setattr(
        NetworkLoader,
        "_build_graph",
        lambda self, **kwargs: pytest.fail("legacy builder must not run"),
    )
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()), builder_backend="columnar_v1"
        ).model_dump(),
    )
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        batch = patched_loader.derive(
            ctx, {"region": region_upstream, "osm": osm_upstream}
        )

    [sentinel] = batch.features
    attrs = sentinel.attributes_json
    assert attrs["network_builder_backend_requested"] == "columnar_v1"
    assert attrs["network_builder_backend_used"] == "columnar_v1"
    assert attrs["network_builder_fallback_used"] is False
    # A rebuild of the same network measures differently, so measurements stay
    # off the sentinel (it would read as changed) and live in meta.json.
    assert "performance" not in attrs
    assert "spill_bytes" not in attrs["extraction"]
    assert attrs["extraction"]["selected_ways"] == 5
    meta = json.loads((Path(attrs["nodes_path"]).parent / "meta.json").read_text())
    assert meta["extraction"]["spill_bytes"] == 128
    performance = meta["performance"]
    assert performance["stage_seconds"]["pbf_read"] == pytest.approx(0.2)
    assert performance["stage_seconds"]["serialize_and_hash"] >= 0
    assert performance["stage_seconds"]["total"] >= 0.3
    assert performance["peak_rss_bytes"] >= 1024
    assert performance["spill_bytes"] == 128
    assert len(attrs["semantic_network_sha256"]) == 64
    # Stage counts must survive into the manifest (they were computed and
    # discarded before): the only user-visible record of filter losses.
    final_component = attrs["stage_counts"]["final_component"]
    assert isinstance(final_component["nodes"], int)
    assert isinstance(final_component["edges"], int)
    assert attrs["profile_bidirectional"] is True
    assert Path(attrs["nodes_path"]).is_file()
    assert Path(attrs["edges_path"]).is_file()
    from ghsci.spatial.network_io import network_tables_from_sentinel_attrs

    rebuilt = network_tables_from_sentinel_attrs(attrs)
    assert len(rebuilt.nodes) == 6
    assert len(rebuilt.edges) == 5
    assert rebuilt.target_crs == _TARGET_CRS
    metrics = recorder.snapshot()
    assert metrics.phases["network.pbf_read"] == pytest.approx(0.2)
    assert metrics.counters["network_nodes"] == 6
    assert metrics.counters["network_edges"] == 5
    assert metrics.counters["network_fallbacks"] == 0


@pytest.mark.unit
def test_identical_projects_share_one_prepared_network_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    def _columnar(self, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        return _synthetic_columnar_result()

    monkeypatch.setattr(NetworkLoader, "_build_columnar", _columnar)
    monkeypatch.setattr(
        NetworkLoader,
        "_build_graph",
        lambda self, **kwargs: pytest.fail("legacy builder must not run"),
    )
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "same.osm.pbf")
    shared_cache = tmp_path / "shared-cache"
    batches = []
    for project in ("project-a", "project-b"):
        ctx = _make_ctx(
            work_dir=tmp_path / project,
            cache_dir=shared_cache,
            params_dict=_net_params(
                feature_type_id=str(uuid4()), builder_backend="columnar_v1"
            ).model_dump(),
        )
        batches.append(
            NetworkLoader().derive(
                ctx, {"region": region_upstream, "osm": osm_upstream}
            )
        )

    assert calls == 1
    first = batches[0].features[0].attributes_json
    second = batches[1].features[0].attributes_json
    assert first["network_artifact_scope"] == "shared"
    assert first["network_cache_key"] == second["network_cache_key"]
    assert first["nodes_path"] == second["nodes_path"]
    assert Path(first["nodes_path"]).is_relative_to(shared_cache)


@pytest.mark.unit
@pytest.mark.parametrize("damage", ["missing", "size", "checksum"])
def test_shared_network_cache_rebuilds_a_corrupt_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    calls = 0

    def _columnar(self, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        return _synthetic_columnar_result()

    monkeypatch.setattr(NetworkLoader, "_build_columnar", _columnar)
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "same.osm.pbf")
    shared_cache = tmp_path / "shared-cache"
    catalog = tmp_path / "control.sqlite"

    def _derive(project: str):
        return NetworkLoader().derive(
            _make_ctx(
                work_dir=tmp_path / project,
                cache_dir=shared_cache,
                cache_catalog_path=catalog,
                params_dict=_net_params(
                    feature_type_id=str(uuid4()), builder_backend="columnar_v1"
                ).model_dump(),
            ),
            {"region": region_upstream, "osm": osm_upstream},
        )

    from ghsci.cache.artifacts import artifact_cache_for
    from ghsci.loaders._artifact_cache import required_artifacts_available
    from ghsci.spatial.network_io import network_tables_from_sentinel_attrs

    first_batch = _derive("project-a")
    first = first_batch.features[0].attributes_json
    assert required_artifacts_available(first_batch.required_artifacts, catalog)
    nodes_path = Path(first["nodes_path"])
    if damage == "missing":
        nodes_path.unlink()
    elif damage == "size":
        nodes_path.write_bytes(nodes_path.read_bytes() + b"corrupt")
    else:
        original = nodes_path.read_bytes()
        nodes_path.write_bytes(b"FAIL" + original[4:])
        # Same-size corruption is checked at the existing periodic hash deadline.
        cache = artifact_cache_for(str(catalog.resolve()))
        cache._repo.mark_artifact_verified(  # noqa: SLF001 - integrity deadline probe
            first_batch.required_artifacts[0].catalog_key,
            now=datetime(2000, 1, 1, tzinfo=UTC),
        )
    assert not required_artifacts_available(first_batch.required_artifacts, catalog)
    second_batch = _derive("project-b")
    second = second_batch.features[0].attributes_json

    assert calls == 2
    assert Path(second["nodes_path"]) != nodes_path
    assert Path(second["nodes_path"]).is_file()
    assert required_artifacts_available(second_batch.required_artifacts, catalog)
    tables = network_tables_from_sentinel_attrs(second)
    assert len(tables.nodes) > 0 and len(tables.edges) > 0


@pytest.mark.unit
def test_columnar_fallback_is_limited_to_enabled_compatibility_failures(
    tmp_path: Path,
    patched_loader: NetworkLoader,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ghsci.loaders.builtins.osm_network_extract import NetworkExtractionError

    def _unavailable(self, **kwargs):  # type: ignore[no-untyped-def]
        raise NetworkExtractionError(
            "compiled simplifier unavailable",
            error_code="columnar_simplifier_unavailable",
        )

    monkeypatch.setattr(NetworkLoader, "_build_columnar", _unavailable)
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            builder_backend="columnar_v1",
            fallback_to_legacy_on_compatibility_error=True,
        ).model_dump(),
    )

    batch = patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    [sentinel] = batch.features
    attrs = sentinel.attributes_json
    assert attrs["network_builder_backend_requested"] == "columnar_v1"
    assert attrs["network_builder_backend_used"] == "legacy_osmnx_xml"
    assert attrs["network_builder_fallback_used"] is True
    assert (
        attrs["network_builder_fallback_error_code"]
        == "columnar_simplifier_unavailable"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("error_code", "fallback_enabled"),
    [
        ("osm_pbf_invalid", True),
        ("columnar_resource_exhausted", True),
        ("columnar_simplifier_unavailable", False),
    ],
)
def test_columnar_never_silently_falls_back(
    tmp_path: Path,
    patched_loader: NetworkLoader,
    monkeypatch: pytest.MonkeyPatch,
    error_code: str,
    fallback_enabled: bool,
) -> None:
    from ghsci.loaders.builtins.osm_network_extract import NetworkExtractionError

    def _failure(self, **kwargs):  # type: ignore[no-untyped-def]
        raise NetworkExtractionError("columnar failure", error_code=error_code)

    monkeypatch.setattr(NetworkLoader, "_build_columnar", _failure)
    monkeypatch.setattr(
        NetworkLoader,
        "_build_graph",
        lambda self, **kwargs: pytest.fail("legacy builder must not run"),
    )
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            builder_backend="columnar_v1",
            fallback_to_legacy_on_compatibility_error=fallback_enabled,
        ).model_dump(),
    )

    with pytest.raises(ExpectationSuiteFailed) as exc:
        patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    assert exc.value.context["error_code"] == error_code


@pytest.mark.unit
def test_fallback_flag_requires_columnar_backend() -> None:
    with pytest.raises(ValidationError, match="requires builder_backend='columnar_v1'"):
        NetworkLoaderParams(
            feature_type_id=str(uuid4()),
            target_crs=_TARGET_CRS,
            builder_backend="legacy_osmnx_xml",
            fallback_to_legacy_on_compatibility_error=True,
        )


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
