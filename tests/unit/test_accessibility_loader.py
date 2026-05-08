"""Tier 2 — AccessibilityLoader: distance computation, predicate
matching, observation emission.

Heavy pandana integration (network build + nearest_pois) is
exercised in the contract tests; here we cover params validation,
the destination-predicate matcher, the null-observation path, and
the sample-point-to-node mapping behavior."""

from __future__ import annotations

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
    """Mimic NetworkLoader's sentinel-with-pickle contract."""
    import pickle

    import shapely.wkb

    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.ids import FeatureTypeId
    from ghsci.storage.interfaces.feature import FeatureRow

    artifact_path = tmp_path / "graph.pickle"
    with artifact_path.open("wb") as fp:
        pickle.dump(graph, fp)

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
            "artifact_path": str(artifact_path),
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
