"""Tier 3 — NetworkLoader end-to-end against project_backend.

Monkeypatches ``NetworkLoader._build_graph`` to return a synthetic canonical
OSMnx graph so the persistence suite stays hermetic. Real PBF extraction is
covered by the focused unit/parity suite.

What the contract tier validates beyond the unit tier: the sentinel
``network`` feature flows through ``backend.apply_curated_write_batch``
and lands in ``curated.feature`` for both backends, and a re-apply
retires the prior sentinel cleanly (deterministic feature_id, the
``ghsci.feature|...`` uuid5 pattern shared with RasterGridLoader / PoiLoader)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import geopandas as gpd
import networkx as nx
import pytest
import shapely.geometry as sg
import shapely.wkb

from ghsci._hashing import sha256_file
from ghsci.loaders.builtins.network import NetworkLoader, NetworkLoaderParams
from ghsci.loaders.builtins.osm_assets import PreparedOsmAsset
from ghsci.loaders.builtins.osm_network_extract import NetworkExtractionManifest
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    LoaderContext,
    RawAsset,
    StandardizedAsset,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.backends import ingestion_run, open_backend, open_project


@pytest.fixture
def project_backend(
    backend_kind: str, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b, project_id).backend, project_id


# The AOI's (12.5°E, 45°N) UTM zone. Web Mercator, which these tests used, measures
# that latitude 1.41 times too long and is refused as a metric CRS there.
_TARGET_CRS = "EPSG:32633"


def _net_params(**kw: Any) -> NetworkLoaderParams:
    """``NetworkLoaderParams`` for tests, injecting the resolver-owned
    ``target_crs`` and disabling simplification for the synthetic graph; these
    tests exercise sentinel/persistence plumbing, not PBF parsing."""
    kw.setdefault("target_crs", _TARGET_CRS)
    kw.setdefault("apply_osmnx_simplify", False)
    kw.setdefault("builder_backend", "legacy_osmnx_xml")
    return NetworkLoaderParams(**kw)


def _node(osmid: int, lon: float, lat: float) -> dict[str, Any]:
    return {
        "osmid": osmid,
        "x": lon,
        "y": lat,
        "street_count": 1,
        "geometry": sg.Point(lon, lat),
    }


def _edge(
    u: int, v: int, length_m: float, c: list[tuple[float, float]]
) -> dict[str, Any]:
    return {
        "u": u,
        "v": v,
        "key": 0,
        "osmid": [u * 1000 + v],
        "oneway": False,
        "highway": "footway",
        "length": length_m,
        "geometry": sg.LineString(c),
    }


def _synthetic_walking_network() -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    corners = [
        (12.5000, 45.0000),
        (12.5010, 45.0000),
        (12.5010, 45.0010),
        (12.5000, 45.0010),
    ]
    nodes = [_node(i + 1, lon, lat) for i, (lon, lat) in enumerate(corners)]
    edges = [
        _edge(1, 2, 78.6, [corners[0], corners[1]]),
        _edge(2, 3, 111.3, [corners[1], corners[2]]),
        _edge(3, 4, 78.6, [corners[2], corners[3]]),
        _edge(4, 1, 111.3, [corners[3], corners[0]]),
    ]
    nodes_df = gpd.GeoDataFrame(nodes, geometry="geometry", crs="EPSG:4326").set_index(
        "osmid"
    )
    edges_df = gpd.GeoDataFrame(edges, geometry="geometry", crs="EPSG:4326").set_index(
        ["u", "v", "key"]
    )
    return nodes_df, edges_df


def _synthetic_columnar_result() -> Any:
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
        read_stats=OsmNetworkReadStats(8, 4, 4, 4, 4, 4, spill_bytes=0),
        stage_counts={"final_component": counts},
        stage_seconds={"pbf_read": 0.1, "total": 0.1},
        peak_rss_bytes=1024,
    )


@pytest.fixture(autouse=True)
def _patch_network_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace expensive PBF construction with a canonical synthetic graph."""

    def _fake_build(
        self: NetworkLoader, *, target_crs: str, **_: Any
    ) -> tuple[Any, NetworkExtractionManifest]:
        import osmnx as ox

        nodes, edges = _synthetic_walking_network()
        graph = ox.project_graph(ox.graph_from_gdfs(nodes, edges), to_crs=target_crs)
        manifest = NetworkExtractionManifest(
            extractor_version="test",
            filter_version="test",
            filter_sha256="0" * 64,
            source_bounds=(12.0, 44.0, 13.0, 46.0),
            source_replication_timestamp=None,
            required_bounds=(12.0, 44.0, 13.0, 46.0),
            seeded_nodes=4,
            selected_nodes=4,
            selected_ways=4,
            source_bytes=1,
            source_passes=3,
            xml_bytes=1,
        )
        return graph, manifest

    monkeypatch.setattr(NetworkLoader, "_build_graph", _fake_build)


def _seed_network_feature_type_and_source(backend: Any) -> tuple[Any, Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="network",
        name="Pedestrian Network",
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="osm_network",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader="NetworkLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "OpenStreetMap",
            "attribution": "© OpenStreetMap contributors",
            "license": "ODbL-1.0",
            "citations": ["https://www.openstreetmap.org/copyright"],
        },
    )
    return ftype, source


_AOI = sg.box(12.490, 44.990, 12.510, 45.010)
_AOI_WKB_HEX = shapely.wkb.dumps(_AOI).hex().upper()


def _make_region_upstream(backend: Any) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    region_ftype = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    region_source = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="x",
        storage_type="vector",
        integration_role="region",
        loader="RegionLoader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    [region_feature] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_ftype.id,
                type_slug="region",
                source_id=region_source.id,
                ingestion_run_id=ingestion_run(backend),
                geometry_wkb_hex=_AOI_WKB_HEX,
                source_record_ref="project_region",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=region_feature.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [region_feature]},
    )


def _make_osm_upstream(pbf_path: Path) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    pbf_path.touch()
    content_sha256 = sha256_file(pbf_path)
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
        input_bytes=pbf_path.stat().st_size,
        output_bytes=pbf_path.stat().st_size,
        seeded_nodes=None,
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
        standardized_asset=StandardizedAsset(
            path=pbf_path.with_suffix(".parquet"),
            contract="vector_v1",
            source_id=source_id,
            ingestion_run_id=ingestion_run_id,
            metadata_json={"prepared_osm": prepared.model_dump(mode="json")},
        ),
    )


def _make_ctx(
    *,
    project_id: ProjectId,
    source_id: DataSourceId,
    work_root: Path,
    params: dict[str, Any],
) -> LoaderContext:
    return LoaderContext(
        project_id=project_id,
        source_id=source_id,
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=work_root / "raw",
        standardized_dir=work_root / "std",
        work_dir=work_root / "work",
        artifact_dir=work_root / "artifacts",
        params=params,
        started_at=datetime.now(UTC),
    )


@pytest.mark.contract
def test_network_loader_round_trips_sentinel_through_backend(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend

    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)

    ctx = _make_ctx(
        project_id=project_id,
        source_id=net_source.id,
        work_root=tmp_path,
        params=_net_params(
            feature_type_id=str(net_ftype.id),
            retain_all=False,
        ).model_dump(),
    )
    batch = NetworkLoader().derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    )
    applied = backend.apply_curated_write_batch(batch)
    assert len(applied["features"]) == 1

    rows = backend.feature.list_current_features(feature_type_slug="network")
    assert len(rows) == 1
    sentinel = rows[0]
    assert sentinel.attributes_json["n_nodes"] == 4
    assert sentinel.attributes_json["n_edges"] == 4
    assert sentinel.attributes_json["artifact_format"] == "geoparquet"
    assert Path(sentinel.attributes_json["nodes_path"]).is_file()
    assert Path(sentinel.attributes_json["edges_path"]).is_file()


@pytest.mark.contract
def test_default_columnar_backend_round_trips_sentinel_through_backend(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, project_id = project_backend
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)
    monkeypatch.setattr(
        NetworkLoader,
        "_build_columnar",
        lambda self, **kwargs: _synthetic_columnar_result(),
    )
    monkeypatch.setattr(
        NetworkLoader,
        "_build_graph",
        lambda self, **kwargs: pytest.fail("default must not invoke legacy"),
    )
    params = NetworkLoaderParams(
        feature_type_id=str(net_ftype.id),
        target_crs=_TARGET_CRS,
        apply_osmnx_simplify=False,
    )
    assert params.builder_backend == "columnar_v1"
    batch = NetworkLoader().derive(
        _make_ctx(
            project_id=project_id,
            source_id=net_source.id,
            work_root=tmp_path,
            params=params.model_dump(),
        ),
        {"region": region_upstream, "osm": osm_upstream},
    )
    [sentinel] = backend.apply_curated_write_batch(batch)["features"]
    assert (
        sentinel.attributes_json["network_builder_backend_requested"] == "columnar_v1"
    )
    assert sentinel.attributes_json["network_builder_backend_used"] == "columnar_v1"
    assert sentinel.attributes_json["network_artifact_scope"] == "project"


@pytest.mark.contract
def test_network_loader_reapply_retires_prior_sentinel(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """A re-apply MUST retire the prior current sentinel. The
    invariant is "at most one is_current=True row per identity
    (feature_type_id, source_id, source_record_ref='network')".

    Note: the sentinel's deterministic uuid5 id is preserved on
    NO-OP re-applies (identical content), but a re-apply that
    produces DIFFERENT nodes/edges paths — which it always does in
    practice, since ``ctx.work_dir`` is per-run-scoped — counts as
    "content changed", so bulk_insert_features takes the
    retire-then-insert path and assigns a fresh uuid4. That's the
    architectural contract for ``bulk_insert_features``. What the test
    asserts is the single-current-row invariant, NOT id stability
    across content-changing re-applies."""
    backend, project_id = project_backend

    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)

    params = _net_params(
        feature_type_id=str(net_ftype.id),
        retain_all=False,
    ).model_dump()

    # First apply (work_dir = apply1/work).
    ctx1 = _make_ctx(
        project_id=project_id,
        source_id=net_source.id,
        work_root=tmp_path / "apply1",
        params=params,
    )
    batch1 = NetworkLoader().derive(
        ctx1, {"region": region_upstream, "osm": osm_upstream}
    )
    applied1 = backend.apply_curated_write_batch(batch1)
    [first_sentinel] = applied1["features"]
    first_nodes = first_sentinel.attributes_json["nodes_path"]
    first_edges = first_sentinel.attributes_json["edges_path"]

    # Second apply (different work_dir → different nodes/edges paths →
    # content differs → retire-then-insert).
    ctx2 = _make_ctx(
        project_id=project_id,
        source_id=net_source.id,
        work_root=tmp_path / "apply2",
        params=params,
    )
    batch2 = NetworkLoader().derive(
        ctx2, {"region": region_upstream, "osm": osm_upstream}
    )
    backend.apply_curated_write_batch(batch2)

    # Exactly ONE current sentinel — the prior one is retired.
    current = backend.feature.list_current_features(feature_type_slug="network")
    assert len(current) == 1
    # The synthetic graph fixture produces identical bytes across
    # applies → identical content hash → the apply2 sentinel's
    # nodes/edges paths live under apply2/std/<sha>/... and match
    # apply1's hash. Codex slice-4 review #1: artifacts are now
    # content-addressed under standardized_dir, NOT scratch
    # work_dir, so the apply1 artifacts stay on disk and any
    # historical (retired) sentinel that references them still loads.
    assert current[0].attributes_json["nodes_path"].endswith("nodes.parquet")
    assert current[0].attributes_json["edges_path"].endswith("edges.parquet")
    assert (
        current[0].attributes_json["artifact_sha256"]
        == first_sentinel.attributes_json["artifact_sha256"]
    )
    # The apply1 artifact files still exist — re-apply did NOT
    # overwrite or remove the prior bytes (the durable landing path
    # is content-addressed; same content lands at a deterministic
    # path that the prior sentinel can keep referencing).
    assert Path(first_nodes).is_file()
    assert Path(first_edges).is_file()


@pytest.mark.contract
def test_network_loader_reapply_with_identical_content_is_no_op(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """When two applies produce IDENTICAL sentinel content (same
    work_dir → same nodes/edges paths → byte-equal attributes_json),
    bulk_insert_features takes the content-equality no-op path and
    preserves the deterministic uuid5 id. This is the path that
    makes scenarios stable across idempotent re-applies."""
    backend, project_id = project_backend

    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)

    params = _net_params(
        feature_type_id=str(net_ftype.id),
        retain_all=False,
    ).model_dump()

    # Same work_root for both applies → same artifact_path → no-op
    # equality match.
    shared_work = tmp_path / "shared"
    ctx1 = _make_ctx(
        project_id=project_id,
        source_id=net_source.id,
        work_root=shared_work,
        params=params,
    )
    batch1 = NetworkLoader().derive(
        ctx1, {"region": region_upstream, "osm": osm_upstream}
    )
    [first_sentinel] = backend.apply_curated_write_batch(batch1)["features"]

    ctx2 = _make_ctx(
        project_id=project_id,
        source_id=net_source.id,
        work_root=shared_work,
        params=params,
    )
    batch2 = NetworkLoader().derive(
        ctx2, {"region": region_upstream, "osm": osm_upstream}
    )
    [second_sentinel] = backend.apply_curated_write_batch(batch2)["features"]

    # Same id — the no-op path returned the existing row unchanged.
    assert second_sentinel.id == first_sentinel.id
    current = backend.feature.list_current_features(feature_type_slug="network")
    assert len(current) == 1


@pytest.mark.contract
def test_network_artifact_lives_under_artifact_dir_not_scratch(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Codex slice-4 review round 2 #1 (HIGH): the artifact_path on
    the sentinel must reference a durable location under
    ``ctx.artifact_dir`` — NOT the scratch ``ctx.standardized_dir`` /
    ``ctx.work_dir``, both of which live under the orchestrator's
    per-run scratch tree and are vulnerable to TTL cleanup."""
    backend, project_id = project_backend
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)

    ctx = _make_ctx(
        project_id=project_id,
        source_id=net_source.id,
        work_root=tmp_path,
        params=_net_params(
            feature_type_id=str(net_ftype.id),
            retain_all=False,
        ).model_dump(),
    )
    batch = NetworkLoader().derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    )
    [sentinel] = batch.features
    artifacts = [
        Path(sentinel.attributes_json["nodes_path"]),
        Path(sentinel.attributes_json["edges_path"]),
    ]

    # Each artifact is under artifact_dir/<sha[:8]>/{nodes,edges}.parquet.
    assert ctx.artifact_dir is not None
    for artifact in artifacts:
        assert artifact.is_relative_to(ctx.artifact_dir), (
            f"artifact {artifact!s} lives outside artifact_dir "
            f"{ctx.artifact_dir!s} — durable contract violated."
        )
        # And explicitly outside both scratch-scoped dirs.
        assert not artifact.is_relative_to(ctx.work_dir), (
            f"artifact {artifact!s} lives under work_dir — would be "
            "lost when scratch is cleaned."
        )
        assert not artifact.is_relative_to(ctx.standardized_dir), (
            f"artifact {artifact!s} lives under standardized_dir, which is "
            "scratch-scoped (scratch_root/<role>/standardized) — would be "
            "lost when scratch is cleaned. Codex slice-4 review round 2 #1."
        )


@pytest.mark.contract
def test_network_artifact_survives_scratch_cleanup(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The codex finding's recommended regression: simulate scratch
    cleanup AFTER a successful apply (operator TTL maintenance,
    deployment rotation, etc.) and verify the sentinel's
    artifact_path still resolves to a readable file."""
    import shutil

    backend, project_id = project_backend
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)

    # Place scratch under a subdir we can blow away; artifact_dir
    # under a SIBLING subdir that survives.
    scratch_root = tmp_path / "scratch"
    artifact_root = tmp_path / "durable"
    artifact_root.mkdir()

    ctx = LoaderContext(
        project_id=project_id,
        source_id=net_source.id,
        ingestion_run_id=ingestion_run(project_backend[0]),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=scratch_root / "raw",
        standardized_dir=scratch_root / "std",
        work_dir=scratch_root / "work",
        artifact_dir=artifact_root,
        params=_net_params(
            feature_type_id=str(net_ftype.id),
            retain_all=False,
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = NetworkLoader().derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    )
    backend.apply_curated_write_batch(batch)
    [sentinel] = backend.feature.list_current_features(feature_type_slug="network")
    nodes_path = Path(sentinel.attributes_json["nodes_path"])
    edges_path = Path(sentinel.attributes_json["edges_path"])
    assert nodes_path.is_file(), "precondition: nodes artifact exists post-apply"
    assert edges_path.is_file(), "precondition: edges artifact exists post-apply"

    # Simulate operator/TTL cleanup of the per-run scratch tree.
    shutil.rmtree(scratch_root, ignore_errors=True)

    # The durable artifacts MUST still be readable — the sentinel's
    # nodes/edges paths keep resolving even after scratch is gone.
    assert nodes_path.is_file(), (
        "scratch cleanup nuked the nodes artifact — the durable contract "
        "is broken (the sentinel reference is now dangling)."
    )
    assert edges_path.is_file(), (
        "scratch cleanup nuked the edges artifact — the durable contract "
        "is broken (the sentinel reference is now dangling)."
    )
    # The recorded content hash is still present and stable.
    assert sentinel.attributes_json["artifact_sha256"]


@pytest.mark.contract
def test_network_loader_raises_clear_error_when_artifact_dir_unset(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """When the runner wasn't configured with a durable artifact
    root, NetworkLoader refuses loud — never silently falls back
    to writing under scratch_dir (which would re-introduce the
    codex slice-4 finding)."""
    backend, project_id = project_backend
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)

    ctx = LoaderContext(
        project_id=project_id,
        source_id=net_source.id,
        ingestion_run_id=ingestion_run(project_backend[0]),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=None,  # NOT configured
        params=_net_params(
            feature_type_id=str(net_ftype.id),
            retain_all=False,
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    with pytest.raises(ValueError, match="artifact_dir"):
        NetworkLoader().derive(ctx, {"region": region_upstream, "osm": osm_upstream})


@pytest.mark.contract
def test_network_artifact_path_is_content_addressed_with_recorded_sha(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The sentinel records the artifact's full sha256 (= sha256(nodes ||
    edges) on disk), so downstream consumers can verify they loaded the bytes
    the sentinel describes. The landing is input-addressed (under
    ``artifact_dir/graph/<input_fingerprint>``) — the recorded sha is the
    integrity check, not the path."""
    import hashlib

    backend, project_id = project_backend
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)

    ctx = _make_ctx(
        project_id=project_id,
        source_id=net_source.id,
        work_root=tmp_path,
        params=_net_params(
            feature_type_id=str(net_ftype.id),
            retain_all=False,
        ).model_dump(),
    )
    batch = NetworkLoader().derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    )
    [sentinel] = batch.features
    nodes_path = Path(sentinel.attributes_json["nodes_path"])
    edges_path = Path(sentinel.attributes_json["edges_path"])
    recorded_sha = sentinel.attributes_json["artifact_sha256"]

    # The content hash is sha256(nodes_bytes || edges_bytes) — verify it
    # matches the bytes on disk.
    digest = hashlib.sha256()
    digest.update(nodes_path.read_bytes())
    digest.update(edges_path.read_bytes())
    assert digest.hexdigest() == recorded_sha
    # Both files share one input-addressed landing dir under the "graph" namespace.
    assert nodes_path.parent == edges_path.parent
    assert nodes_path.parent.parent.name == "graph"


@pytest.mark.contract
def test_network_loader_failed_run_leaves_no_orphan_in_work_dir(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codex slice-4 review #1: a failed derive() (e.g. empty graph
    after build) must NOT leave a half-written orphan in work_dir.
    Validation runs BEFORE staging, AND any exception during
    promotion cleans up the staging file."""
    backend, project_id = project_backend
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)

    # Force the build to return an empty graph (AOI doesn't intersect
    # any streets).
    def _empty_build(self: NetworkLoader, **_: Any) -> tuple[nx.MultiDiGraph, None]:
        return nx.MultiDiGraph(crs="EPSG:4326"), None

    monkeypatch.setattr(NetworkLoader, "_build_graph", _empty_build)

    ctx = _make_ctx(
        project_id=project_id,
        source_id=net_source.id,
        work_root=tmp_path,
        params=_net_params(
            feature_type_id=str(net_ftype.id),
        ).model_dump(),
    )
    from ghsci.storage.errors import ExpectationSuiteFailed

    with pytest.raises(ExpectationSuiteFailed):
        NetworkLoader().derive(ctx, {"region": region_upstream, "osm": osm_upstream})

    # No staging or landing parquet anywhere — failed run is hermetic.
    work_parquets = (
        list(ctx.work_dir.rglob("*.parquet")) if ctx.work_dir.exists() else []
    )
    std_parquets = (
        list(ctx.standardized_dir.rglob("*.parquet"))
        if ctx.standardized_dir.exists()
        else []
    )
    assert work_parquets == [], f"failed derive() left orphan: {work_parquets!r}"
    assert std_parquets == [], f"failed derive() promoted artifact: {std_parquets!r}"


@pytest.mark.contract
def test_network_graph_build_reused_across_runs_unless_forced(
    project_backend: tuple[Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Input-addressed Tier-2 cache: a rebuild with unchanged inputs SKIPS the
    expensive graph build (the reported network inefficiency). force_refresh
    rebuilds; the sentinel still resolves to the cached parquet either way."""
    backend, project_id = project_backend
    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)
    params = _net_params(
        feature_type_id=str(net_ftype.id), retain_all=False
    ).model_dump()

    builds = {"n": 0}
    real_build = NetworkLoader._build_graph

    def _counting_build(self: NetworkLoader, **kw: Any) -> Any:
        builds["n"] += 1
        return real_build(self, **kw)

    monkeypatch.setattr(NetworkLoader, "_build_graph", _counting_build)

    def _derive(*, force: bool) -> Any:
        ctx = _make_ctx(
            project_id=project_id,
            source_id=net_source.id,
            work_root=tmp_path / "shared",  # same artifact_dir across runs
            params=params,
        ).model_copy(update={"force_refresh": force})
        [sentinel] = (
            NetworkLoader()
            .derive(ctx, {"region": region_upstream, "osm": osm_upstream})
            .features
        )
        return sentinel

    s1 = _derive(force=False)
    assert builds["n"] == 1
    # Second run, unchanged inputs → cache HIT, no rebuild; same artifact path.
    s2 = _derive(force=False)
    assert builds["n"] == 1
    assert s2.attributes_json["nodes_path"] == s1.attributes_json["nodes_path"]
    assert (
        s2.attributes_json["artifact_sha256"] == s1.attributes_json["artifact_sha256"]
    )
    assert s2.attributes_json["n_nodes"] == s1.attributes_json["n_nodes"]
    # force_refresh → rebuild even on a warm cache.
    _derive(force=True)
    assert builds["n"] == 2
