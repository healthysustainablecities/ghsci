"""Tier 2 — NetworkLoader graph-building pipeline.

Exercises the consolidate / prune / project / geoparquet / sentinel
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
from ghsci.loaders.runner import LoaderRunResult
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
    production) so call sites only specify the knobs they exercise."""
    kw.setdefault("target_crs", "EPSG:3857")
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
def test_params_reject_non_positive_intersection_tolerance() -> None:
    with pytest.raises(ValidationError):
        _net_params(feature_type_id=str(uuid4()), intersection_tolerance_m=0)
    with pytest.raises(ValidationError):
        _net_params(feature_type_id=str(uuid4()), intersection_tolerance_m=-1)


@pytest.mark.unit
def test_params_reject_zero_connection_threshold() -> None:
    with pytest.raises(ValidationError):
        _net_params(feature_type_id=str(uuid4()), connection_threshold=0)


@pytest.mark.unit
def test_params_accept_none_for_optional_pruning() -> None:
    p = _net_params(
        feature_type_id=str(uuid4()),
        intersection_tolerance_m=None,
        connection_threshold=None,
    )
    assert p.intersection_tolerance_m is None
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
            intersection_tolerance_m=None,  # skip consolidation: simpler counts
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
            intersection_tolerance_m=None,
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
            intersection_tolerance_m=None,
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
    import pyarrow.parquet as pq

    from ghsci.loaders.builtins._network_io import load_network_graph

    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()

    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            retain_all=False,
            intersection_tolerance_m=None,
        ).model_dump(),
    )
    batch = patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    [sentinel] = batch.features

    nodes_path = Path(sentinel.attributes_json["nodes_path"])
    edges_path = Path(sentinel.attributes_json["edges_path"])
    assert nodes_path.is_file()
    assert edges_path.is_file()

    # The geometry columns carry GeoArrow extension metadata.
    assert (
        pq.read_schema(nodes_path).field("geometry").metadata[b"ARROW:extension:name"]
        == b"geoarrow.point"
    )
    assert (
        pq.read_schema(edges_path).field("geometry").metadata[b"ARROW:extension:name"]
        == b"geoarrow.linestring"
    )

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

    # Note: we set intersection_tolerance_m=None here because the
    # synthetic 4-node-square fixture isn't a real road network —
    # OSMnx's ``consolidate_intersections(dead_ends=False)`` would
    # collapse our pretend square (whose nodes have only 2 incident
    # edges, so are "bends" rather than intersections) down to zero,
    # and the empty-graph gate would trip. The provenance contract
    # being tested here is that whatever the operator passed lands
    # verbatim in attributes_json — orthogonal to the consolidation
    # algorithm itself, which is exercised at the contract tier
    # against a more realistic graph fixture.
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            profile="walking",
            retain_all=True,
            intersection_tolerance_m=None,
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
    assert attrs["intersection_tolerance_m"] is None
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
        params_dict=_net_params(
            feature_type_id=str(uuid4()), intersection_tolerance_m=None
        ).model_dump(),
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
def test_apply_osmnx_simplify_default_is_false() -> None:
    """Default leaves the pyrosm-equivalent topology intact —
    no degree-2 chain collapse. Operators opt-in to simplify
    explicitly when reproducing legacy v0 graph shape."""
    p = _net_params(feature_type_id=str(uuid4()))
    assert p.apply_osmnx_simplify is False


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
            intersection_tolerance_m=None,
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
    """The gate is wired the other way: with default
    ``apply_osmnx_simplify=False`` the simplify call is skipped."""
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
            intersection_tolerance_m=None,
        ).model_dump(),
    )
    patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
    assert called["n"] == 0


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
            intersection_tolerance_m=None,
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
            intersection_tolerance_m=None,
        ).model_dump(),
    )
    with pytest.raises(ValueError, match="nonexistent_region"):
        patched_loader.derive(ctx, {"region": region_upstream, "osm": osm_upstream})
