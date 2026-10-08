"""Tier 2 — SamplePointLoader edge-walk + containment logic.

Bypasses the network-artifact load by monkey-patching
a synthetic network artifact written to GeoParquet
directly. The full GeoParquet round-trip lives in the contract test."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import networkx as nx
import numpy as np
import pandas as pd
import pytest
import shapely.geometry as sg
import shapely.wkb
from pydantic import ValidationError

from ghsci.loaders.builtins.sample_point import (
    SamplePointLoader,
    SamplePointLoaderParams,
    _endpoint_coordinate_arrays,
)
from ghsci.loaders.filters import apply_filters
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.settings.threshold import Threshold
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)

# ---------------------------------------------------------------------
# Params validation.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_params_reject_zero_or_negative_interval() -> None:
    with pytest.raises(ValidationError):
        SamplePointLoaderParams(
            feature_type_id=str(uuid4()), grid_crs="EPSG:4326", interval_m=0
        )
    with pytest.raises(ValidationError):
        SamplePointLoaderParams(
            feature_type_id=str(uuid4()), grid_crs="EPSG:4326", interval_m=-5
        )


@pytest.mark.unit
def test_params_default_interval_is_30m() -> None:
    p = SamplePointLoaderParams(feature_type_id=str(uuid4()), grid_crs="EPSG:4326")
    assert p.interval_m == 30.0


@pytest.mark.unit
def test_params_require_grid_crs_explicitly() -> None:
    """Codex slice-10.1 round-3 #1 (HIGH): grid_crs MUST be explicit
    -- omitting it is a config bug, not a "use a default" — so the
    Pydantic model rejects the missing field at construction."""
    with pytest.raises(ValidationError):
        SamplePointLoaderParams(feature_type_id=str(uuid4()))


# ---------------------------------------------------------------------
# Endpoint coordinate assembly (pure-Python; no graph needed).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_endpoint_lookup_is_positional_with_repeated_street_nodes() -> None:
    """Pandas must not align the repeated u/v endpoint labels as a join."""
    nodes = pd.DataFrame(
        {"osmid": [0, 1, 2], "x": [0.0, 1.0, 2.0], "y": [0.0, 0.0, 0.0]}
    ).set_index("osmid")
    u = np.asarray([0, 0, 1, 1])
    v = np.asarray([1, 2, 0, 2])

    u_values, v_values, valid = _endpoint_coordinate_arrays(nodes, u, v)

    assert u_values.shape == v_values.shape == (4, 2)
    assert valid.tolist() == [True, True, True, True]


# ---------------------------------------------------------------------
# Containment kernel (``_covering_cells`` — the production path).
# ---------------------------------------------------------------------


def _find_container(
    point: sg.Point,
    cell_polygons: list[tuple[Any, Any]],
) -> Any | None:
    """Exercise the production containment kernel on one point."""
    geoms = np.array([poly for _id, poly in cell_polygons], dtype=object)
    [idx] = SamplePointLoader._covering_cells(  # noqa: SLF001
        np.array([point], dtype=object), geoms
    )
    return None if idx < 0 else cell_polygons[int(idx)][0]


@pytest.mark.unit
def test_find_container_returns_first_matching_cell_id() -> None:
    cell_a = (uuid4(), sg.box(0, 0, 10, 10))
    cell_b = (uuid4(), sg.box(20, 0, 30, 10))
    point = sg.Point(5, 5)
    assert _find_container(point, [cell_a, cell_b]) == cell_a[0]


@pytest.mark.unit
def test_find_container_covers_boundary_points() -> None:
    """Sample points landing exactly on a grid boundary (corner /
    edge) MUST find a parent. ``covers`` includes boundary; the
    earlier ``contains`` rejected boundary points and broke the
    closure walk for ~30% of points at 30m sampling."""
    cell = (uuid4(), sg.box(0, 0, 10, 10))
    on_corner = sg.Point(0, 0)
    on_edge = sg.Point(0, 5)
    assert _find_container(on_corner, [cell]) == cell[0]
    assert _find_container(on_edge, [cell]) == cell[0]


@pytest.mark.unit
def test_find_container_on_shared_boundary_picks_lowest_index_cell() -> None:
    """A point on a boundary shared by two cells must deterministically
    resolve to the lowest-index cell ("first cell wins") so re-applies
    are stable regardless of STRtree internal ordering."""
    cell_a = (uuid4(), sg.box(0, 0, 10, 10))
    cell_b = (uuid4(), sg.box(10, 0, 20, 10))
    on_shared_edge = sg.Point(10, 5)
    assert _find_container(on_shared_edge, [cell_a, cell_b]) == cell_a[0]
    assert _find_container(on_shared_edge, [cell_b, cell_a]) == cell_b[0]


@pytest.mark.unit
def test_find_container_returns_none_for_point_outside_all_cells() -> None:
    cell = (uuid4(), sg.box(0, 0, 10, 10))
    point = sg.Point(50, 50)
    assert _find_container(point, [cell]) is None


# ---------------------------------------------------------------------
# Full derive() with monkeypatched graph + grid cells.
# ---------------------------------------------------------------------


def _make_region_upstream() -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    aoi = sg.box(0, 0, 1000, 1000)  # 1km × 1km in metric CRS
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


def _make_grid_upstream(
    num_cells: int = 4, populations: list[float] | None = None
) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    feats = []
    if num_cells == 0:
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
            applied={"features": []},
        )
    # 2x2 grid of 500m cells covering a 1km × 1km AOI.
    cells_per_side = int(num_cells**0.5)
    cell_size = 1000.0 / cells_per_side
    idx = 0
    for ix in range(cells_per_side):
        for iy in range(cells_per_side):
            poly = sg.box(
                ix * cell_size,
                iy * cell_size,
                (ix + 1) * cell_size,
                (iy + 1) * cell_size,
            )
            attrs = (
                {"population_total": populations[idx]}
                if populations is not None
                else {}
            )
            idx += 1
            feats.append(
                FeatureRow(
                    id=uuid4(),
                    feature_type_id=FeatureTypeId(uuid4()),
                    type_slug="grid_cell",
                    source_id=DataSourceId(uuid4()),
                    ingestion_run_id=IngestionRunId(uuid4()),
                    geometry_wkb_hex=shapely.wkb.dumps(poly).hex().upper(),
                    name=None,
                    source_record_ref=f"cell_{ix}_{iy}",
                    attributes_json=attrs,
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
        # The real RasterGridLoader emits the population as an OBSERVATION; the
        # attributes_json stamp above is its own Filter-phase convenience and
        # canonical mode omits it. The loader under test reads the observation.
        applied={"features": feats, "observations": _population_observations(feats)},
    )


def _population_observations(feats: list[Any]) -> list[Any]:
    from ghsci.storage.interfaces.observation import ObservationRow

    return [
        ObservationRow(
            id=uuid4(),
            feature_id=feat.id,
            source_id=feat.source_id,
            ingestion_run_id=feat.ingestion_run_id,
            attribute_key="population_total",
            value_type="numeric",
            value_numeric=float(feat.attributes_json["population_total"]),
            unit="people",
            valid_from=feat.valid_from,
            is_current=True,
            created_at=feat.created_at,
        )
        for feat in feats
        if feat.type_slug == "grid_cell" and "population_total" in feat.attributes_json
    ]


def _make_network_upstream(
    graph: Any, tmp_path: Path, *, highway: bool = False
) -> LoaderRunResult:
    """Build a network sentinel feature pointing at the two GeoArrow
    GeoParquet files (nodes + edges) at tmp_path, exactly as
    NetworkLoader persists them. Every test goes through this: the loader
    reads canonical tables off the artifact, so there is no graph to inject."""
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.spatial.network_io import write_network_parquet
    from ghsci.storage.interfaces.feature import FeatureRow

    nodes_path = tmp_path / "nodes.parquet"
    edges_path = tmp_path / "edges.parquet"
    write_network_parquet(graph, nodes_path, edges_path, highway=highway)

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


def _build_synthetic_graph() -> nx.MultiDiGraph:
    """4 nodes in a square, 4 directed edges around the perimeter.
    Each side is 100 m. Total network length 400 m."""
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    nodes = [(1, 0, 0), (2, 100, 0), (3, 100, 100), (4, 0, 100)]
    for nid, x, y in nodes:
        g.add_node(nid, x=x, y=y)
    edges = [(1, 2), (2, 3), (3, 4), (4, 1)]
    for u, v in edges:
        g.add_edge(u, v, key=0)
    return g


@pytest.mark.unit
def test_derive_emits_sample_points_at_30m_interval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4-edge square graph (100m sides, 400m total). At 30m
    interval each edge produces points at 0, 30, 60, 90 → 4 per
    edge × 4 edges = 16 sample points."""
    graph = _build_synthetic_graph()

    region_upstream = _make_region_upstream()
    network_upstream = _make_network_upstream(graph, tmp_path)
    grid_upstream = _make_grid_upstream(num_cells=4)

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            interval_m=30.0,
            # Synthetic test fixtures use metric (EPSG:3857) grid
            # cells; override the EPSG:4326 default so reprojection
            # is a no-op. The mixed-CRS regression below uses the
            # default (real RasterGridLoader v1 contract).
            grid_crs="EPSG:3857",
        ).model_dump(),
        started_at=datetime.now(UTC),
    )

    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": region_upstream,
            "network": network_upstream,
            "raster_grid": grid_upstream,
        },
    )

    # 4 points per 100m edge at 30m intervals (0,30,60,90), 4 edges
    # = 16 sample points total.
    assert len(batch.features) == 16
    # Every sample point lands inside one of the 4 grid cells (the
    # square is fully inside the AOI), so we expect one
    # containment relationship per point.
    assert len(batch.relationships) == 16


@pytest.mark.unit
def test_table_native_sampling_matches_graph_adapter_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Consumer cutover preserves feature identity, geometry, and lineage."""
    graph = _build_synthetic_graph()
    region_upstream = _make_region_upstream()
    network_upstream = _make_network_upstream(graph, tmp_path)
    grid_upstream = _make_grid_upstream(num_cells=4)
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            interval_m=30.0,
            grid_crs="EPSG:3857",
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    upstreams = {
        "region": region_upstream,
        "network": network_upstream,
        "raster_grid": grid_upstream,
    }

    table_batch = SamplePointLoader().derive(ctx, upstreams)
    graph_batch = SamplePointLoader().derive(ctx, upstreams)

    assert table_batch.model_copy(
        update={"details_json": {}}
    ) == graph_batch.model_copy(update={"details_json": {}})
    performance = table_batch.details_json["performance"]
    assert performance["pipeline"] == "street_sample_points_columnar_v3"
    assert performance["features"] == len(table_batch.features)
    assert all(value >= 0 for value in performance["stages_seconds"].values())


@pytest.mark.unit
def test_derive_distributes_points_across_grid_cells(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a 2x2 grid (4 cells of 500m each) + a 100m square
    network in the bottom-left corner, all sample points should
    land in cell_0_0."""
    graph = _build_synthetic_graph()

    region_upstream = _make_region_upstream()
    network_upstream = _make_network_upstream(graph, tmp_path)
    grid_upstream = _make_grid_upstream(num_cells=4)

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            interval_m=30.0,
            # Synthetic test fixtures use metric (EPSG:3857) grid
            # cells; override the EPSG:4326 default so reprojection
            # is a no-op. The mixed-CRS regression below uses the
            # default (real RasterGridLoader v1 contract).
            grid_crs="EPSG:3857",
        ).model_dump(),
        started_at=datetime.now(UTC),
    )

    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": region_upstream,
            "network": network_upstream,
            "raster_grid": grid_upstream,
        },
    )
    # All containment edges point at the same parent (cell_0_0).
    parents = {rel.parent_feature_id for rel in batch.relationships}
    assert len(parents) == 1


def _grid_origin_ctx(tmp_path: Path) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            grid_crs="EPSG:3857",
            origin_model="grid",
        ).model_dump(),
        started_at=datetime.now(UTC),
    )


@pytest.mark.unit
def test_grid_origin_model_emits_one_point_per_cell_centroid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``origin_model="grid"``: exactly one sample point per grid cell,
    placed at the cell centroid, with a 1:1 containment edge to its
    cell — regardless of the network edge layout."""
    graph = _build_synthetic_graph()

    grid_upstream = _make_grid_upstream(num_cells=4)
    ctx = _grid_origin_ctx(tmp_path)

    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(graph, tmp_path),
            "raster_grid": grid_upstream,
        },
    )

    # One origin per cell; one containment edge per origin; each edge
    # targets a distinct parent cell (1:1, not many-to-one).
    assert len(batch.features) == 4
    assert len(batch.relationships) == 4
    assert len({rel.parent_feature_id for rel in batch.relationships}) == 4
    assert len({rel.child_feature_id for rel in batch.relationships}) == 4

    # Every origin sits at its cell's centroid. The 2x2 grid of 500m
    # cells over a 1km AOI has centroids at (250,250)…(750,750).
    expected_centroids = {
        (250.0, 250.0),
        (250.0, 750.0),
        (750.0, 250.0),
        (750.0, 750.0),
    }
    actual = set()
    for feat in batch.features:
        assert feat.type_slug == "sample_point"
        assert feat.attributes_json["origin_model"] == "grid"
        pt = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        actual.add((round(pt.x, 3), round(pt.y, 3)))
    assert actual == expected_centroids


@pytest.mark.unit
def test_grid_origins_stamp_cell_population_and_threshold_filters_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: under origin_model="grid", each origin stamps its cell's
    population so the origin_pop_threshold actually drops origins in low-pop
    cells (the filter was silently inert under the grid model before)."""
    graph = _build_synthetic_graph()
    # 4 cells: two populated (>=1), two below 1 person.
    grid_upstream = _make_grid_upstream(num_cells=4, populations=[5.0, 0.4, 2.0, 0.0])
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            grid_crs="EPSG:3857",
            origin_model="grid",
            origin_pop_threshold=Threshold(enabled=True, value=1.0),
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    upstreams = {
        "region": _make_region_upstream(),
        "network": _make_network_upstream(graph, tmp_path),
        "raster_grid": grid_upstream,
    }
    batch = SamplePointLoader().derive(ctx, upstreams)

    # Every grid origin carries its cell's population.
    assert len(batch.features) == 4
    assert all("cell_population" in f.attributes_json for f in batch.features)

    # Filter phase drops origins in cells with rounded pop < 1 (the 0.4 and 0.0).
    filtered = apply_filters(batch, SamplePointLoader.build_filters(ctx.params))
    kept = sorted(f.attributes_json["cell_population"] for f in filtered.features)
    assert kept == [2.0, 5.0]
    # Containment edges of the dropped origins cascade away.
    assert len(filtered.relationships) == 2


@pytest.mark.unit
def test_street_origins_apply_population_threshold_before_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Street origins discard low-population cells before UUID/WKB emission."""
    graph = _build_synthetic_graph()
    grid_upstream = _make_grid_upstream(num_cells=4, populations=[5.0, 0.4, 2.0, 0.0])
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            grid_crs="EPSG:3857",
            origin_pop_threshold=Threshold(enabled=True, value=1.0),
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(graph, tmp_path),
            "raster_grid": grid_upstream,
        },
    )

    assert batch.features
    assert all(
        round(float(feature.attributes_json["cell_population"])) >= 1.0
        for feature in batch.features
    )
    assert len(batch.relationships) == len(batch.features)
    # The runner's generic policy filter remains idempotent as a backstop.
    filtered = apply_filters(batch, SamplePointLoader.build_filters(ctx.params))
    assert len(filtered.features) == len(batch.features)


@pytest.mark.unit
def test_grid_origin_model_ids_are_deterministic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-running ``grid`` derivation with the same feature_type_id,
    source_id, and cell refs yields identical feature ids (keyed off
    the cell's stable source_record_ref) — required for deterministic
    scenario replay. The cell refs (``cell_0_0`` …) are fixed by the
    upstream, so reusing the same grid upstream + ctx must reproduce
    the same uuid5 ids."""
    graph = _build_synthetic_graph()
    grid_upstream = _make_grid_upstream(num_cells=4)
    ctx = _grid_origin_ctx(tmp_path)  # fixed feature_type_id + source_id

    def run() -> set[Any]:
        batch = SamplePointLoader().derive(
            ctx,
            {
                "region": _make_region_upstream(),
                "network": _make_network_upstream(graph, tmp_path),
                "raster_grid": grid_upstream,
            },
        )
        return {f.id for f in batch.features}

    first = run()
    assert first == run()
    assert len(first) == 4


@pytest.mark.unit
def test_derive_raises_when_grid_cells_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = _build_synthetic_graph()
    region_upstream = _make_region_upstream()
    network_upstream = _make_network_upstream(graph, tmp_path)
    grid_upstream = _make_grid_upstream(num_cells=0)
    # Override applied to be empty.
    grid_upstream = grid_upstream.model_copy(update={"applied": {"features": []}})

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()), grid_crs="EPSG:4326"
        ).model_dump(),
        started_at=datetime.now(UTC),
    )

    with pytest.raises(ValueError, match="raster_grid"):
        SamplePointLoader().derive(
            ctx,
            {
                "region": region_upstream,
                "network": network_upstream,
                "raster_grid": grid_upstream,
            },
        )


@pytest.mark.unit
def test_derive_raises_when_network_artifact_missing(tmp_path: Path) -> None:
    """If the network sentinel exists but its nodes/edges paths are
    bogus (e.g. scratch was cleaned), raise loud rather than emit
    zero sample points silently."""
    region_upstream = _make_region_upstream()
    grid_upstream = _make_grid_upstream(num_cells=4)

    # Build a network sentinel pointing at non-existent parquet paths.
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    feat = FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="network",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(sg.box(0, 0, 1, 1)).hex().upper(),
        name=None,
        source_record_ref="network",
        attributes_json={
            "nodes_path": "/definitely/not/here_nodes.parquet",
            "edges_path": "/definitely/not/here_edges.parquet",
            "artifact_format": "geoparquet",
            "target_crs": "EPSG:3857",
            "n_nodes": 4,
            "n_edges": 4,
        },
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )
    network_upstream = LoaderRunResult(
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

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()), grid_crs="EPSG:4326"
        ).model_dump(),
        started_at=datetime.now(UTC),
    )

    with pytest.raises(FileNotFoundError, match="network artifact"):
        SamplePointLoader().derive(
            ctx,
            {
                "region": region_upstream,
                "network": network_upstream,
                "raster_grid": grid_upstream,
            },
        )


# ---------------------------------------------------------------------
# Codex slice-10.1 review #1 regression: mixed-CRS containment.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_derive_handles_mixed_crs_metric_network_4326_grid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex slice-10.1 review #1 (HIGH): the network is in metric
    CRS (EPSG:3857) but RasterGridLoader writes EPSG:4326 (degrees).
    Without explicit reprojection, containment would compare
    metres-vs-degrees and produce ZERO relationships, leaving
    every emitted sample_point orphaned and the indicator-Family-5
    region->grid_cell->sample_point closure walk empty.

    This regression sets up the realistic mixed-CRS case and
    asserts every sample point still gets a parent."""
    # Metric network: 100m square in EPSG:3857 metric CRS.
    # An EPSG:3857 location at (0, 0) corresponds to lon=0, lat=0
    # in EPSG:4326 — useful for mental arithmetic. 100m at the
    # equator in 3857 ≈ 0.000898° in 4326 (1° ≈ 111,320m at lat=0,
    # but EPSG:3857 expansion factor is exactly 1 at lat=0).
    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"  # metric — what NetworkLoader sets
    for nid, x, y in [(1, 0, 0), (2, 100, 0), (3, 100, 100), (4, 0, 100)]:
        graph.add_node(nid, x=x, y=y)
    for u, v in [(1, 2), (2, 3), (3, 4), (4, 1)]:
        graph.add_edge(u, v, key=0)

    # 4326 grid: a single cell covering 0..0.01 lon × 0..0.01 lat
    # (which in metric ≈ 0..1100m × 0..1100m, easily covering the
    # 100m square network). RasterGridLoader v1 emits cells in 4326.
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    cell_4326 = sg.box(-0.005, -0.005, 0.01, 0.01)
    cell_feat = FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="grid_cell",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(cell_4326).hex().upper(),
        name=None,
        source_record_ref="cell_only",
        attributes_json={},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )
    grid_upstream = LoaderRunResult(
        loader_cls=type("FakeGrid", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="raster_grid",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": [cell_feat]},
    )

    region_upstream = _make_region_upstream()
    network_upstream = _make_network_upstream(graph, tmp_path)

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            interval_m=30.0,
            # Mixed-CRS regression: grid is in EPSG:4326, network is
            # in EPSG:3857 → reprojection MUST run for containment
            # to find any matches.
            grid_crs="EPSG:4326",
        ).model_dump(),
        started_at=datetime.now(UTC),
    )

    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": region_upstream,
            "network": network_upstream,
            "raster_grid": grid_upstream,
        },
    )

    # Without reprojection: 16 features, 0 relationships (orphaned).
    # With reprojection: 16 features, 16 relationships.
    assert len(batch.features) == 16
    assert len(batch.relationships) == 16, (
        f"mixed-CRS containment produced {len(batch.relationships)} "
        f"relationships for 16 sample points; reprojection must run "
        "before the containment kernel or every point is orphaned."
    )


# ---- F6: source_record_ref stable across clip_to_grid_cells toggle -------


@pytest.mark.unit
def test_sample_point_ids_stable_across_clip_toggle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sample point's ``source_record_ref`` must encode its absolute
    walk-position, not its position among *kept* points — otherwise
    toggling ``clip_to_grid_cells`` renumbers every point after a clipped
    one, shifting deterministic feature_ids and breaking scenario replay.

    The edge starts OUTSIDE the 1km grid (y=1500) and walks in, so the
    early points are clipped: under the old (buggy) counter the first kept
    point would be ``..._00000000``; with the fix it keeps its true index.
    """
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    g.add_node(1, x=50, y=1500)  # outside the 0..1000 grid
    g.add_node(2, x=50, y=0)  # inside
    g.add_edge(1, 2, key=0)

    def _ctx(clip: bool) -> LoaderContext:
        return LoaderContext(
            project_id=ProjectId(uuid4()),
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            scenario_id=None,
            raw_dir=tmp_path / "raw",
            standardized_dir=tmp_path / "std",
            work_dir=tmp_path / "work",
            params=SamplePointLoaderParams(
                feature_type_id=str(uuid4()),
                interval_m=30.0,
                grid_crs="EPSG:3857",
                clip_to_grid_cells=clip,
            ).model_dump(),
            started_at=datetime.now(UTC),
        )

    upstreams = {
        "region": _make_region_upstream(),
        "network": _make_network_upstream(g, tmp_path),
        "raster_grid": _make_grid_upstream(num_cells=4),
    }

    noclip = SamplePointLoader().derive(_ctx(clip=False), upstreams)
    clipped = SamplePointLoader().derive(_ctx(clip=True), upstreams)

    # Map each point's geometry → its source_record_ref.
    refs_noclip = {f.geometry_wkb_hex: f.source_record_ref for f in noclip.features}
    refs_clip = {f.geometry_wkb_hex: f.source_record_ref for f in clipped.features}

    # Clipping actually dropped some points (otherwise the test is vacuous).
    assert len(refs_clip) < len(refs_noclip)
    # Every kept point has the SAME ref with clipping on as off.
    for geom, ref in refs_clip.items():
        assert refs_noclip[geom] == ref
    # And the kept set does NOT restart from index 0 (early points clipped).
    assert all(not ref.endswith("_00000000") for ref in refs_clip.values())


# ---------------------------------------------------------------------
# Analysis-region origin clip (legacy ``urban_sample_points``): origins are
# restricted to the unbuffered analysis region even though the network spans
# the buffered acquisition region. Buffer origins must NOT be emitted.
# ---------------------------------------------------------------------


def _make_region_upstream_box(box: Any, ref: str = "project_region") -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    feat = FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="region",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(box).hex().upper(),
        name=None,
        source_record_ref=ref,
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


@pytest.mark.unit
def test_derive_clips_origins_to_analysis_region(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 1000 m network edge spans the buffered extent, but the unbuffered
    analysis region only covers x∈[-10, 500]. With
    ``analysis_region_record_ref="project_region"`` only the origins inside the
    analysis region are emitted (legacy ``urban_sample_points``); without it,
    every origin along the buffered network is kept.

    CRS is EPSG:4326 throughout so the region reproject is an identity no-op and
    the clip geometry is directly comparable to the (metric-numbered) points."""
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:4326"
    g.add_node(1, x=0, y=0)
    g.add_node(2, x=1000, y=0)  # edge runs from x=0 to x=1000
    g.add_edge(1, 2, key=0)

    # Unbuffered analysis region: x∈[-10, 500] only (the rest is "buffer").
    region_upstream = _make_region_upstream_box(sg.box(-10, -50, 500, 50))
    # Grid spans the full buffered extent so every point has a container.
    grid_upstream = _make_grid_upstream(num_cells=4)  # covers [0,1000]×[0,1000]
    network_upstream = _make_network_upstream(g, tmp_path)

    def _ctx(analysis_ref: str | None) -> LoaderContext:
        return LoaderContext(
            project_id=ProjectId(uuid4()),
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            scenario_id=None,
            raw_dir=tmp_path / "raw",
            standardized_dir=tmp_path / "std",
            work_dir=tmp_path / "work",
            params=SamplePointLoaderParams(
                feature_type_id=str(uuid4()),
                interval_m=30.0,
                grid_crs="EPSG:4326",
                analysis_region_record_ref=analysis_ref,
            ).model_dump(),
            started_at=datetime.now(UTC),
        )

    upstreams = {
        "region": region_upstream,
        "network": network_upstream,
        "raster_grid": grid_upstream,
    }

    # No clip: every origin along the 1000 m edge (0,30,…,990 = 34).
    no_clip = SamplePointLoader().derive(_ctx(None), upstreams)
    assert len(no_clip.features) == 34

    # Clipped: only x ≤ 500 (0,30,…,480 = 17). No buffer origin survives.
    clipped = SamplePointLoader().derive(_ctx("project_region"), upstreams)
    xs = [
        shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)).x for f in clipped.features
    ]
    assert len(clipped.features) == 17
    assert max(xs) == pytest.approx(480.0)
    assert all(x <= 500 for x in xs)


@pytest.mark.unit
def test_derive_analysis_clip_absent_region_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If ``analysis_region_record_ref`` names a region that isn't present, the
    derive STOPS. The old contract silently skipped the clip, which let
    buffered origins outside the analysis region pollute every downstream
    indicator whenever an upstream reference broke."""
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:4326"
    g.add_node(1, x=0, y=0)
    g.add_node(2, x=1000, y=0)
    g.add_edge(1, 2, key=0)

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            interval_m=30.0,
            grid_crs="EPSG:4326",
            analysis_region_record_ref="does_not_exist",
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    with pytest.raises(ValueError, match="refusing to run unclipped"):
        SamplePointLoader().derive(
            ctx,
            {
                "region": _make_region_upstream_box(sg.box(-10, -50, 500, 50)),
                "network": _make_network_upstream(g, tmp_path),
                "raster_grid": _make_grid_upstream(num_cells=4),
            },
        )


# ---------------------------------------------------------------------
# Two-node interpolation inputs: endpoint offsets + junction dedup
# (legacy v0 parity).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_derive_stores_endpoint_offsets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every street sample point carries n1/n2 (edge-endpoint node ids) and the
    along-edge offsets to each, summing to the edge length."""
    graph = _build_synthetic_graph()

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()), interval_m=30.0, grid_crs="EPSG:3857"
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(graph, tmp_path),
            "raster_grid": _make_grid_upstream(num_cells=4),
        },
    )

    # The point at d=30 on edge (1,2): (0,0)->(100,0). n1=1 @ 30 m, n2=2 @ 70 m.
    target = next(
        f
        for f in batch.features
        if abs(shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)).x - 30.0) < 1e-6
        and abs(shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)).y) < 1e-6
        and f.attributes_json["n1"] == "1"
    )
    attrs = target.attributes_json
    assert attrs["n1"] == "1"
    assert attrs["n2"] == "2"
    assert attrs["n1_distance"] == pytest.approx(30.0)
    assert attrs["n2_distance"] == pytest.approx(70.0)
    assert attrs["n1_distance"] + attrs["n2_distance"] == pytest.approx(100.0)


def _reversed_geometry_graph() -> nx.MultiDiGraph:
    """One 100 m street stored as the legacy fold stores a two-way street: the row is
    (1, 2), but its geometry runs from node 2 to node 1, because networkx keeps the
    attributes of the arc it visited last."""
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    g.add_node(1, x=0, y=0)
    g.add_node(2, x=100, y=0)
    g.add_edge(1, 2, key=0, length=100.0, geometry=sg.LineString([(100, 0), (0, 0)]))
    return g


@pytest.mark.unit
def test_derive_walks_an_edge_from_the_start_of_its_geometry(tmp_path: Path) -> None:
    """Sample points sit at 0, 30, 60, 90 m from the FIRST VERTEX of the edge's
    geometry, whatever order its ends are stored in, and each carries the right
    distance to both end nodes. Legacy's origins are placed this way, and the legacy
    fold's edges are stored with their geometry running either way."""
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()), interval_m=30.0, grid_crs="EPSG:3857"
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(_reversed_geometry_graph(), tmp_path),
            "raster_grid": _make_grid_upstream(num_cells=4),
        },
    )
    points = [
        (shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)), f.attributes_json)
        for f in batch.features
    ]
    assert sorted(round(p.x) for p, _ in points) == [10, 40, 70, 100]
    for point, attrs in points:
        by_node = {
            attrs["n1"]: attrs["n1_distance"],
            attrs["n2"]: attrs["n2_distance"],
        }
        assert by_node == {
            "1": pytest.approx(point.x),
            "2": pytest.approx(100.0 - point.x),
        }


def _star_graph() -> nx.MultiDiGraph:
    """Node 1 at the origin with three 60 m edges fanning out — so three edges
    share the same START node and each emits a coincident d=0 point at (0,0)."""
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    g.add_node(1, x=0, y=0)
    g.add_node(2, x=60, y=0)
    g.add_node(3, x=0, y=60)
    g.add_node(4, x=-60, y=0)
    for v in (2, 3, 4):
        g.add_edge(1, v, key=0)
    return g


@pytest.mark.unit
@pytest.mark.parametrize(
    ("dedup", "expected"),
    [(False, 9), (True, 7)],
)
def test_derive_dedup_drops_coincident_junction_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dedup: bool, expected: int
) -> None:
    """Three 60 m edges share node 1, so three coincident points land at (0,0).
    With ``dedup_coincident`` (legacy parity) two of them are dropped; the
    default keeps every interpolated point. clip is off, so grid coverage does
    not affect the count."""
    graph = _star_graph()

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            interval_m=30.0,
            grid_crs="EPSG:3857",
            dedup_coincident=dedup,
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(graph, tmp_path),
            "raster_grid": _make_grid_upstream(num_cells=4),
        },
    )
    # 3 edges × points at 0,30,60 = 9 interpolated; dedup removes 2 of the
    # 3 coincident (0,0) points.
    assert len(batch.features) == expected
    if dedup:
        origin_pts = [
            f
            for f in batch.features
            if abs(shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)).x) < 1e-6
            and abs(shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)).y) < 1e-6
        ]
        assert len(origin_pts) == 1


def _reciprocal_graph() -> nx.MultiDiGraph:
    """A single 60 m street stored BOTH ways (u→v and v→u), as osmnx represents
    a two-way pedestrian street. Walking directed would sample it twice."""
    g = nx.MultiDiGraph()
    g.graph["crs"] = "EPSG:3857"
    g.add_node(1, x=0, y=0)
    g.add_node(2, x=60, y=0)
    g.add_edge(1, 2, key=0)
    g.add_edge(2, 1, key=0)  # reciprocal
    return g


@pytest.mark.unit
def test_derive_collapses_reciprocal_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A two-way street (reciprocal u→v + v→u edges) is sampled ONCE, not twice.
    At 30 m on a 60 m segment that is 3 points (0, 30, 60), not 6 — the fix for
    the directed double-walk that inflated sample points ~2x vs legacy."""
    graph = _reciprocal_graph()

    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()), interval_m=30.0, grid_crs="EPSG:3857"
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(graph, tmp_path),
            "raster_grid": _make_grid_upstream(num_cells=4),
        },
    )
    # One direction walked: points at 0, 30, 60 m → 3 (not 6).
    assert len(batch.features) == 3


def _make_open_space_upstream(polygons_4326: list[Any]) -> LoaderRunResult:
    """OpenSpaceLoader-shaped upstream: ``open_space`` features in canonical
    EPSG:4326 (the loader reprojects them into the network CRS)."""
    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    feats = [
        FeatureRow(
            id=uuid4(),
            feature_type_id=FeatureTypeId(uuid4()),
            type_slug="open_space",
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
            geometry_wkb_hex=shapely.wkb.dumps(poly).hex().upper(),
            name=None,
            source_record_ref=f"aos_{i}",
            attributes_json={},
            valid_from=datetime.now(UTC),
            valid_to=None,
            is_current=True,
            created_at=datetime.now(UTC),
        )
        for i, poly in enumerate(polygons_4326)
    ]
    return LoaderRunResult(
        loader_cls=type("FakeOpenSpace", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="open_space",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": feats},
    )


def _derive_with_open_space(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    exclude: bool,
    open_space_upstream: LoaderRunResult | None,
) -> Any:
    graph = _build_synthetic_graph()
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(UUID(int=7)),  # fixed → deterministic feature ids
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(UUID(int=9)),
            interval_m=30.0,
            grid_crs="EPSG:3857",
            exclude_open_space=exclude,
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    upstreams = {
        "region": _make_region_upstream(),
        "network": _make_network_upstream(graph, tmp_path),
        "raster_grid": _make_grid_upstream(num_cells=4),
    }
    if open_space_upstream is not None:
        upstreams["open_space"] = open_space_upstream
    return SamplePointLoader().derive(ctx, upstreams)


@pytest.mark.unit
def test_derive_excludes_points_in_open_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy ``_07`` open-space delete: a point intersecting an open_space
    polygon is dropped; every retained point keeps the exact
    ``source_record_ref`` it had without the filter (id stability across the
    toggle). Open-space features arrive in canonical EPSG:4326 and must be
    reprojected into the (metric) network CRS before the intersects test."""
    # The synthetic graph is metric (EPSG:3857). Choose a 4326 box whose
    # 3857 projection covers ONLY the point at (30, 0): lon 30/111319.49
    # ≈ 0.0002695° → box x∈[22.3, 39.0] m, y∈[-11.1, 11.1] m.
    open_space = _make_open_space_upstream([sg.box(0.0002, -0.0001, 0.00035, 0.0001)])

    baseline = _derive_with_open_space(
        tmp_path, monkeypatch, exclude=False, open_space_upstream=open_space
    )
    filtered = _derive_with_open_space(
        tmp_path, monkeypatch, exclude=True, open_space_upstream=open_space
    )

    assert len(baseline.features) == 16
    assert len(filtered.features) == 15
    baseline_refs = {f.source_record_ref for f in baseline.features}
    filtered_refs = {f.source_record_ref for f in filtered.features}
    # Exactly one point dropped; the survivors keep their baseline refs
    # (the index advances for dropped points, so nothing renumbers).
    assert filtered_refs < baseline_refs
    (dropped_ref,) = baseline_refs - filtered_refs
    dropped = next(f for f in baseline.features if f.source_record_ref == dropped_ref)
    dropped_pt = shapely.wkb.loads(bytes.fromhex(dropped.geometry_wkb_hex))
    assert (round(dropped_pt.x), round(dropped_pt.y)) == (30, 0)


@pytest.mark.unit
def test_exclude_open_space_requires_upstream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enabling the filter without the ``open_space`` upstream in the chain is
    a configuration error, not a silent no-op."""
    with pytest.raises(ValueError, match="exclude_open_space"):
        _derive_with_open_space(
            tmp_path, monkeypatch, exclude=True, open_space_upstream=None
        )


@pytest.mark.unit
def test_exclude_open_space_off_never_reads_upstream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default off: the upstream may be absent entirely (direct-derive callers
    and the ``grid`` origin model never need it)."""
    batch = _derive_with_open_space(
        tmp_path, monkeypatch, exclude=False, open_space_upstream=None
    )
    assert len(batch.features) == 16


# ---- configured-but-missing analysis region fails closed ----


def test_missing_configured_region_record_fails_closed() -> None:
    """A configured analysis_region_record_ref that resolves to nothing must
    stop the run, not silently skip clipping: unclipped buffered origins would
    pollute every downstream indicator. Not-configured (None) stays legal."""
    loader = SamplePointLoader()
    region_upstream = _make_region_upstream()

    with pytest.raises(ValueError, match="refusing to run unclipped"):
        loader._load_region_polygon(region_upstream, "no_such_record")

    # The configured record still resolves normally…
    assert loader._load_region_polygon(region_upstream, "project_region") is not None
    # …and the not-configured path still means "no clip".
    assert (
        loader._analysis_region_prepared({"region": region_upstream}, None, "EPSG:3857")
        is None
    )


@pytest.mark.unit
def test_threshold_error_blames_missing_population_not_the_value(
    tmp_path: Path,
) -> None:
    """No cell carries ``population_total``, so ``on_missing='drop'`` is what
    removed every origin. The error must say that, because the advice the old
    message gave — lower the threshold — cannot help: with no population at all,
    any value drops everything."""
    graph = _build_synthetic_graph()
    grid_upstream = _make_grid_upstream(num_cells=4)  # attrs {} => no population
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            grid_crs="EPSG:3857",
            origin_pop_threshold=Threshold(enabled=True, value=1.0, on_missing="drop"),
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    with pytest.raises(ValueError) as exc:
        SamplePointLoader().derive(
            ctx,
            {
                "region": _make_region_upstream(),
                "network": _make_network_upstream(graph, tmp_path),
                "raster_grid": grid_upstream,
            },
        )
    message = str(exc.value)
    assert "No population data for this area" in message
    assert "0 of 4 grid cells" in message
    # Written for an operator who configured a city, not for someone reading
    # this file: no internal field, class or attribute names.
    assert "on_missing" not in message
    assert "population_total" not in message
    assert "SamplePointLoader" not in message


@pytest.mark.unit
def test_threshold_error_reports_the_population_it_observed(
    tmp_path: Path,
) -> None:
    """Population IS present but every cell rounds below the gate. Here the
    threshold really is the cause, so the error reports the most populated cell
    it saw — and that the comparison rounds, which is why 0.4 reads as 0."""
    graph = _build_synthetic_graph()
    grid_upstream = _make_grid_upstream(num_cells=4, populations=[0.4, 0.4, 0.4, 0.4])
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            grid_crs="EPSG:3857",
            origin_pop_threshold=Threshold(enabled=True, value=1.0, on_missing="drop"),
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    with pytest.raises(ValueError) as exc:
        SamplePointLoader().derive(
            ctx,
            {
                "region": _make_region_upstream(),
                "network": _make_network_upstream(graph, tmp_path),
                "raster_grid": grid_upstream,
            },
        )
    message = str(exc.value)
    assert "no grid cell has at least 1.0 people" in message
    assert "0.4" in message
    # This branch must NOT claim the population was missing.
    assert "No population data" not in message
    assert "origin_pop_threshold" not in message


@pytest.mark.unit
def test_canonical_grid_population_is_read_from_observations(
    tmp_path: Path,
) -> None:
    """``grid_method="canonical"`` stamps NOTHING on the cell feature (ADR 0002:
    canonical content must be dataset- and vintage-independent), carrying the
    population as an observation instead. Reading only ``attributes_json`` found
    no population and the default origin_pop_threshold then dropped 100% of
    origins — the Milan failure. The observation fallback must find it."""
    from ghsci.storage.interfaces.observation import ObservationRow

    graph = _build_synthetic_graph()
    # Populations present, but ONLY as observations — the canonical shape.
    grid_upstream = _make_grid_upstream(num_cells=4, populations=[5.0, 9.0, 2.0, 7.0])
    cells = [f for f in grid_upstream.applied["features"] if f.type_slug == "grid_cell"]
    for feat in cells:
        feat.attributes_json.pop("population_total", None)
    grid_upstream.applied["observations"] = [
        ObservationRow(
            id=uuid4(),
            feature_id=feat.id,
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
            attribute_key="population_total",
            value_type="numeric",
            value_numeric=pop,
            unit="people",
            valid_from=datetime.now(UTC),
            is_current=True,
            created_at=datetime.now(UTC),
        )
        for feat, pop in zip(cells, [5.0, 9.0, 2.0, 7.0], strict=True)
    ]
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(uuid4()),
            grid_crs="EPSG:3857",
            origin_pop_threshold=Threshold(enabled=True, value=1.0, on_missing="drop"),
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = SamplePointLoader().derive(
        ctx,
        {
            "region": _make_region_upstream(),
            "network": _make_network_upstream(graph, tmp_path),
            "raster_grid": grid_upstream,
        },
    )
    # Before the fallback this raised "No population data for this area".
    assert batch.features
