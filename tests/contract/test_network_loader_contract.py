"""Tier 3 — NetworkLoader end-to-end against project_backend.

Monkeypatches ``NetworkLoader._read_pbf_to_gdfs`` to return synthetic
nodes + edges GeoDataFrames so the suite stays hermetic (no real PBF
needed; pyrosm + OSMnx PBF parsing are exercised in M8 slice 4 perf
tests against a real Geofabrik extract).

What the contract tier validates beyond the unit tier: the sentinel
``network`` feature flows through ``backend.apply_curated_write_batch``
and lands in ``curated.feature`` for both backends, and a re-apply
retires the prior sentinel cleanly (deterministic feature_id, the
``ghsci.feature|...`` uuid5 pattern shared with GridLoader / PoiLoader)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import geopandas as gpd
import pytest
import shapely.geometry as sg
import shapely.wkb

from ghsci.loaders.builtins.network import NetworkLoader, NetworkLoaderParams
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext, RawAsset
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(project_id), project_id
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path / "data"),
                    "global_db_path": str(tmp_path / "data" / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "data" / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend.open_project_backend(project_id), project_id
        finally:
            backend.close()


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


@pytest.fixture(autouse=True)
def _patch_pyrosm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the pyrosm PBF read seam with the synthetic network so
    the contract suite needs no PBF file on disk and no pyrosm
    upstream behavior assumptions."""

    def _fake_read(
        self: NetworkLoader, **_: Any
    ) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
        return _synthetic_walking_network()

    monkeypatch.setattr(NetworkLoader, "_read_pbf_to_gdfs", _fake_read)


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
        integration_role="urban_region",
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
                ingestion_run_id=IngestionRunId(uuid4()),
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

    pbf_path.touch()  # the loader checks pbf_path.exists() before delegating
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
        params=NetworkLoaderParams(
            feature_type_id=str(net_ftype.id),
            retain_all=False,
            intersection_tolerance_m=None,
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
    assert sentinel.attributes_json["artifact_format"] == "pickle"
    assert Path(sentinel.attributes_json["artifact_path"]).is_file()


@pytest.mark.contract
def test_network_loader_reapply_retires_prior_sentinel(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """A re-apply MUST retire the prior current sentinel. The
    invariant is "at most one is_current=True row per identity
    (feature_type_id, source_id, source_record_ref='network')".

    Note: the sentinel's deterministic uuid5 id is preserved on
    NO-OP re-applies (identical content), but a re-apply that
    produces a DIFFERENT artifact_path — which it always does in
    practice, since ``ctx.work_dir`` is per-run-scoped — counts as
    "content changed", so bulk_insert_features takes the
    retire-then-insert path and assigns a fresh uuid4. That's the
    architectural contract per
    src/ghsci/storage/memory/feature.py:114-122. What the test
    asserts is the single-current-row invariant, NOT id stability
    across content-changing re-applies."""
    backend, project_id = project_backend

    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)

    params = NetworkLoaderParams(
        feature_type_id=str(net_ftype.id),
        retain_all=False,
        intersection_tolerance_m=None,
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
    first_artifact = first_sentinel.attributes_json["artifact_path"]

    # Second apply (different work_dir → different artifact_path →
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
    # The current row is the SECOND apply's (its artifact_path
    # points at apply2/work, not apply1/work).
    assert current[0].attributes_json["artifact_path"] != first_artifact
    assert (
        current[0]
        .attributes_json["artifact_path"]
        .endswith("apply2/work/network.pickle")
    )


@pytest.mark.contract
def test_network_loader_reapply_with_identical_content_is_no_op(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """When two applies produce IDENTICAL sentinel content (same
    work_dir → same artifact_path → byte-equal attributes_json),
    bulk_insert_features takes the content-equality no-op path and
    preserves the deterministic uuid5 id. This is the path that
    makes scenarios stable across idempotent re-applies."""
    backend, project_id = project_backend

    region_upstream = _make_region_upstream(backend)
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    net_ftype, net_source = _seed_network_feature_type_and_source(backend)

    params = NetworkLoaderParams(
        feature_type_id=str(net_ftype.id),
        retain_all=False,
        intersection_tolerance_m=None,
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
