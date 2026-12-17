"""Tier 2 — region-grain reporting covariates (indicator-unification Phase 3).

Covers the ``city_profile.py`` region indicators (``pop_per_sqkm``, ``region_population``,
``region_area_sqkm``, ``intersection_count``, ``intersections_per_sqkm``,
``urban_sample_point_count``, and the grid-grain ``grid_sample_point_count``) and pins
the **final unified catalog count = 55**. The region covariates clip to the unbuffered
analysis region; these tests exercise that clip directly.
"""

from __future__ import annotations

import importlib
import math
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
import shapely.wkb

from ghsci.indicators import indicator_registry
from ghsci.indicators._input_resolver import point_features_of
from ghsci.indicators._result_writer import batch_rows
from ghsci.indicators.builtins import city_profile
from ghsci.indicators.builtins._accessibility_config import SAMPLE_POINT_KEYS
from ghsci.indicators.builtins.city_profile import (
    IntersectionCountParams,
    compute_region_area_sqkm,
    compute_region_population,
)
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.roi._geometry import geodesic_area_km2
from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.ids import (
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
)
from ghsci.storage.interfaces.feature import FeatureRow

pytestmark = pytest.mark.unit

# The point counts are generated kernels, module attributes named by slug.
compute_grid_sample_point_count = city_profile.grid_sample_point_count
compute_intersection_count = city_profile.intersection_count
compute_urban_sample_point_count = city_profile.urban_sample_point_count


def compute_pop_per_sqkm(ctx: Any, inputs: dict[str, Any], params: Any) -> Any:
    """``pop_per_sqkm`` is a ratio of two stored results (``city_profile.RATIOS``):
    ``region_population`` over ``region_area_sqkm``, each computed from these inputs
    and handed to the ratio as the worker would."""
    population = {
        row.feature_id: row.value
        for row in compute_region_population(ctx, inputs, params)
    }
    area = {
        row.feature_id: row.value
        for row in compute_region_area_sqkm(ctx, {"region": inputs["region"]}, params)
    }
    return batch_rows(
        city_profile.pop_per_sqkm(ctx, {"population": population, "area": area}, params)
    )


def compute_intersections_per_sqkm(
    ctx: Any, inputs: dict[str, Any], params: IntersectionCountParams
) -> Any:
    """``intersections_per_sqkm`` is ``intersection_count`` over ``region_area_sqkm``
    (``city_profile.RATIOS``), each computed from these inputs."""
    count = {
        row.feature_id: row.value
        for row in compute_intersection_count(ctx, inputs, params)
    }
    area = {
        row.feature_id: row.value
        for row in compute_region_area_sqkm(ctx, {"region": inputs["region"]}, None)
    }
    return batch_rows(
        city_profile.intersections_per_sqkm(ctx, {"count": count, "area": area}, None)
    )


def _ctx(version: str = "legacy_v0") -> Any:
    """The one thing the population covariates read from their context."""
    return SimpleNamespace(methodology=resolve_methodology(version))


def _points(rows: list[Any]) -> Any:
    """Sample-point rows as the ``points`` projection the resolver hands over."""
    return point_features_of(rows, SAMPLE_POINT_KEYS)


@pytest.fixture(autouse=True)
def _restore_indicator_registry() -> Iterator[None]:
    snapshot = dict(indicator_registry._kernels)  # noqa: SLF001
    try:
        yield
    finally:
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(snapshot)  # noqa: SLF001


# ---- test fixtures (duck-typed feature rows) ------------------------


def _feat(
    type_slug: str,
    geom: Any,
    *,
    attrs: dict[str, Any] | None = None,
    fid: Any = None,
    source_record_ref: str | None = None,
) -> FeatureRow:
    return FeatureRow(
        id=fid or uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug=type_slug,
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(geom).hex().upper(),
        name=None,
        source_record_ref=source_record_ref or f"{type_slug}_{uuid4()}",
        attributes_json=attrs or {},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )


def _network_sentinel(graph: Any, tmp_path: Path) -> FeatureRow:
    from ghsci.spatial.network_io import write_network_parquet

    nodes_path = tmp_path / "nodes.parquet"
    edges_path = tmp_path / "edges.parquet"
    write_network_parquet(graph, nodes_path, edges_path)
    return _feat(
        "network",
        sg.box(-1, -1, 1, 1),
        attrs={
            "nodes_path": str(nodes_path),
            "edges_path": str(edges_path),
            "target_crs": graph.graph["crs"],
            "artifact_sha256": uuid4().hex,
        },
    )


# ---- catalog count + registration -----------------------------------


def _all_specs() -> list[Any]:
    indicator_registry._kernels.clear()  # noqa: SLF001
    import ghsci.indicators.builtins._rollups as rollups
    import ghsci.indicators.builtins.access_scores as access_scores
    import ghsci.indicators.builtins.accessibility as accessibility
    import ghsci.indicators.builtins.city_profile as city_profile
    import ghsci.indicators.builtins.composites as composites
    import ghsci.indicators.builtins.green_space as green_space
    import ghsci.indicators.builtins.grid_accessibility as grid_accessibility
    import ghsci.indicators.builtins.urban_heat as urban_heat

    for module in (
        accessibility,
        access_scores,
        composites,
        grid_accessibility,
        rollups,
        city_profile,
        green_space,
        urban_heat,
    ):
        importlib.reload(module)
    return indicator_registry.all_specs()


def test_final_unified_catalog_count() -> None:
    """The unified catalog: 34 (post-Phase-1) + 14 grid/city promotions
    (Phase 2) + 4 region covariates (Phase 3) + 3 legacy-parity adds
    (``region_population``, ``region_area_sqkm``, ``grid_sample_point_count``)
    = 55, with zero ``__legacy``. Legacy-parity steps added
    ``all_cities_walkability`` (S5.1) and the two walking-threshold flags (S5.3) and the
    above-the-25-city-median flag (S5.2), each with its regional share, and the three
    sample-point distances and three scores restored by S2.6 (large open space, stops
    with service every 30 and every 20 minutes) = 62. S3.6 adds the four grid columns
    of the population grid that legacy kept (``grid_area_sqkm``, ``grid_population``,
    ``grid_intersection_count``, ``grid_intersections_per_sqkm``) = 66. S4.2 adds the
    four unweighted regional means of the ``local_*`` grid indicators
    (``mean_nh_pop_density``, ``mean_nh_intersection_density``, ``mean_daily_living``,
    ``mean_walkability``) = 70. The legacy core gaps add the three published terms of
    ``all_cities_walkability`` (``z_*``) and the below-the-median flag with its regional
    share (G1, 5), and four destination summaries for each of the nine POI categories
    (G2, 36, since retired) = 111. Green space adds the four members of its access family
    (``large_public_green_space``) and green cover at grid and region = 117. Urban heat
    adds its 16 grid indicators and 15 of them at the region = 148. The share of
    people with a heat index adds its grid flag and its regional share = 150.
    The chain above stops at 150 and the test asserted 152 before the destination
    changes (two indicators are not itemised in it). Retiring the 36 destination
    summaries (G2) and routing the six food & drink categories (+24: distance, score,
    grid score and regional share each) gives 152 - 36 + 24 = 140. The walking distance
    per grid cell (``grid_distance_<key>_m``, the 15 routed destinations and
    ``pt_any``) adds 16: 156."""
    specs = _all_specs()
    assert len(specs) == 156
    assert not [s for s in specs if "__legacy" in s.slug]


def test_covariates_register_region_grain() -> None:
    _all_specs()
    expected = {
        "pop_per_sqkm": "people_per_km2",
        "region_population": "people",
        "region_area_sqkm": "km2",
        "intersection_count": "count",
        "intersections_per_sqkm": "intersections_per_km2",
        "urban_sample_point_count": "count",
    }
    # The densities are ratios of stored results (``city_profile.RATIOS``).
    ratios = {
        "pop_per_sqkm": {"population": "region_population", "area": "region_area_sqkm"},
        "intersections_per_sqkm": {
            "count": "intersection_count",
            "area": "region_area_sqkm",
        },
    }
    for slug, unit in expected.items():
        spec = indicator_registry.get_spec(slug)
        assert spec.result_grain == "region"
        # The sample-point count also reads the grid's per-cell counts (S4.5), so it is
        # chained to that indicator; the others are measured from features.
        assert spec.computation_kind == (
            "composite"
            if slug == "urban_sample_point_count" or slug in ratios
            else "direct"
        )
        assert spec.unit == unit
        if slug in ratios:
            assert {
                alias: inp.dependency_indicator_slug
                for alias, inp in spec.inputs.items()
            } == ratios[slug]
            continue
        # Every measured covariate reads the region feature so it can clip to the
        # unbuffered analysis region.
        assert "region" in spec.inputs


def test_grid_sample_point_count_registers_grid_grain_in_shared_family() -> None:
    _all_specs()
    spec = indicator_registry.get_spec("grid_sample_point_count")
    assert spec.result_grain == "grid_cell"
    assert spec.computation_kind == "direct"
    assert spec.unit == "count"
    # Grouped by the materialised sample_point -> grid_cell containment edge; no network
    # input, so no reprojection.
    assert spec.inputs["pts"].grouped_by == "grid_cell"
    assert spec.inputs["pts"].aggregation == "count"
    assert spec.inputs["cells"].projection == "ids"
    assert "network" not in spec.inputs
    # One concept at two grains: shares its metric_family with the region twin.
    assert spec.metric_family == "sample_point_count"
    assert indicator_registry.get_spec("urban_sample_point_count").metric_family == (
        "sample_point_count"
    )


def test_intersection_covariates_default_to_legacy_tolerance() -> None:
    assert IntersectionCountParams().intersection_count_tolerance_m == 12.0


# ---- pop_per_sqkm ----------------------------------------------------


def test_pop_per_sqkm_sums_grouped_population_over_region_area() -> None:
    # A ~1.23 km² box near the equator (0.01° ≈ 1.11 km in lat).
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.01, 0.01),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    from pyproj import Geod

    area_km2 = (
        abs(
            Geod(ellps="WGS84").geometry_area_perimeter(
                shapely.wkb.loads(bytes.fromhex(region.geometry_wkb_hex))
            )[0]
        )
        / 1_000_000.0
    )
    c0, c1 = uuid4(), uuid4()
    inputs = {
        "region": [region],
        # projection="values_with_nulls" → dict[cell_id, population | None].
        "pop": {c0: 600.0, c1: 400.0},
        # cell_overlap is ALSO grouped_by="region": it is the containment set, so it
        # names every cell in the region. Both lie wholly inside, so the coverage
        # weighting is a no-op and the regional population is the plain sum.
        "cell_overlap": {region.id: {c0: 1.0, c1: 1.0}},
    }
    rows = list(compute_pop_per_sqkm(_ctx(), inputs, None))
    assert len(rows) == 1
    assert rows[0].feature_id == region.id
    assert rows[0].value == pytest.approx(1000.0 / area_km2)


def test_pop_per_sqkm_weights_boundary_cells_by_coverage() -> None:
    """Regional population is Σ(population_total × analysis_region_overlap_fraction).

    A cell 30 % inside the region brings 30 % of its people — not all of them (the old
    rule, for anything ≥10 %), and not none of them (the old rule, below 10 %)."""
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.01, 0.01),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    area_km2 = geodesic_area_km2(
        shapely.wkb.loads(bytes.fromhex(region.geometry_wkb_hex))
    )
    inside, boundary, sliver = uuid4(), uuid4(), uuid4()
    inputs = {
        "region": [region],
        "pop": {inside: 1000.0, boundary: 1000.0, sliver: 1000.0},
        "cell_overlap": {region.id: {inside: 1.0, boundary: 0.3, sliver: 0.05}},
    }
    rows = list(compute_pop_per_sqkm(_ctx(), inputs, None))
    # 1000·1.0 + 1000·0.3 + 1000·0.05 = 1350 people, NOT 3000 (all-in) and NOT 1300
    # (the 5 % sliver silently dropped).
    assert rows[0].value == pytest.approx(1350.0 / area_km2)
    # The boundary rule is the population's: the density is a ratio of stored results
    # and carries no lineage of its own.
    (population,) = compute_region_population(_ctx(), inputs, None)
    assert population.lineage_json["population_boundary_method"] == (
        "source_pixel_population_share"
    )


def test_pop_per_sqkm_raises_when_a_contributing_cell_has_no_coverage() -> None:
    """A cell whose overlap fraction is missing cannot be apportioned. Treating the
    absence as 1.0 would over-count it; as 0.0 would erase it. Neither is a guess worth
    making silently."""
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.01, 0.01),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    cell = uuid4()
    inputs: dict[str, Any] = {
        "region": [region],
        "pop": {cell: 1000.0},
        # The cell IS in the region (it has an edge) but carries no fraction.
        "cell_overlap": {region.id: {cell: None}},
    }
    with pytest.raises(PreconditionFailedError, match="no usable"):
        list(compute_pop_per_sqkm(_ctx(), inputs, None))


def test_pop_per_sqkm_raises_when_a_contained_cell_has_no_population() -> None:
    """A scenario ``observation_remove`` must not quietly shrink the city.

    This is the case the old kernel *structurally could not see*: it iterated the
    observations it had, so a removed observation simply never appeared, and looked
    exactly like a cell that was never in the region. Driving the loop from the
    containment set means the cell is present, its population is absent, and that is an
    error — missing is not zero.
    """
    region = _feat(
        "region", sg.box(0, 0, 0.01, 0.01), source_record_ref=REGION_SOURCE_RECORD_REF
    )
    present, removed = uuid4(), uuid4()
    inputs: dict[str, Any] = {
        "region": [region],
        # `removed` is in the region (it has an edge) but its observation is gone.
        "pop": {present: 600.0},
        "cell_overlap": {region.id: {present: 1.0, removed: 1.0}},
    }
    with pytest.raises(PreconditionFailedError, match="has no population"):
        list(compute_pop_per_sqkm(_ctx(), inputs, None))


def test_pop_per_sqkm_raises_on_a_null_population() -> None:
    """A null population observation is unknown, not zero — the old kernel skipped it."""
    region = _feat(
        "region", sg.box(0, 0, 0.01, 0.01), source_record_ref=REGION_SOURCE_RECORD_REF
    )
    cell = uuid4()
    inputs: dict[str, Any] = {
        "region": [region],
        "pop": {cell: None},
        "cell_overlap": {region.id: {cell: 1.0}},
    }
    with pytest.raises(PreconditionFailedError, match="has no population"):
        list(compute_pop_per_sqkm(_ctx(), inputs, None))


def test_pop_per_sqkm_picks_unbuffered_region_only() -> None:
    unbuffered = _feat(
        "region", sg.box(0, 0, 0.01, 0.01), source_record_ref=REGION_SOURCE_RECORD_REF
    )
    buffered = _feat(
        "region", sg.box(-1, -1, 1, 1), source_record_ref="project_region_buffered"
    )
    c_in, c_buf = uuid4(), uuid4()
    inputs = {
        "region": [buffered, unbuffered],
        "pop": {c_in: 500.0, c_buf: 9999.0},
        "cell_overlap": {unbuffered.id: {c_in: 1.0}, buffered.id: {c_buf: 1.0}},
    }
    rows = list(compute_pop_per_sqkm(_ctx(), inputs, None))
    assert len(rows) == 1
    assert rows[0].feature_id == unbuffered.id  # buffered region ignored


def test_pop_per_sqkm_emits_nothing_when_no_population() -> None:
    region = _feat(
        "region", sg.box(0, 0, 0.01, 0.01), source_record_ref=REGION_SOURCE_RECORD_REF
    )
    inputs: dict[str, Any] = {"region": [region], "pop": {}, "cell_overlap": {}}
    assert list(compute_pop_per_sqkm(_ctx(), inputs, None)) == []


# ---- urban_sample_point_count ---------------------------------------


def test_urban_sample_point_count_clips_to_analysis_region() -> None:
    # Region + sample points share a metric CRS here for a deterministic clip:
    # the network sentinel declares target_crs == the region's storage CRS, so
    # the reproject is identity and the box bounds are the metric bounds.
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 100.0, 100.0),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    sentinel = _feat("network", sg.box(-1, -1, 1, 1), attrs={"target_crs": "EPSG:4326"})
    inside = [_feat("sample_point", sg.Point(10, 10)) for _ in range(3)]
    outside = [_feat("sample_point", sg.Point(500, 500))]
    inputs = {
        "region": [region],
        "network": [sentinel],
        "sample_points": _points(inside + outside),
    }
    rows = list(compute_urban_sample_point_count(None, inputs, None))
    assert len(rows) == 1
    assert rows[0].feature_id == region.id
    assert rows[0].value == 3  # the 3 inside; the buffer-side point excluded


def test_urban_sample_point_count_includes_points_on_the_region_boundary() -> None:
    """``covers``, not ``contains``: a street sample lying exactly on the
    region's boundary is in the region. Sample points sit on streets, and
    streets are exactly where administrative boundaries are drawn."""
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 100.0, 100.0),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    sentinel = _feat("network", sg.box(-1, -1, 1, 1), attrs={"target_crs": "EPSG:4326"})
    on_edge = [
        _feat("sample_point", sg.Point(0.0, 40.0)),
        _feat("sample_point", sg.Point(100.0, 100.0)),
    ]
    inputs = {
        "region": [region],
        "network": [sentinel],
        "sample_points": _points([_feat("sample_point", sg.Point(10, 10)), *on_edge]),
    }
    (row,) = compute_urban_sample_point_count(None, inputs, None)
    assert row.value == 3


def test_urban_sample_point_count_needs_network_sentinel() -> None:
    region = _feat(
        "region", sg.box(0, 0, 100, 100), source_record_ref=REGION_SOURCE_RECORD_REF
    )
    inputs: dict[str, Any] = {
        "region": [region],
        "network": [],
        "sample_points": _points([_feat("sample_point", sg.Point(10, 10))]),
    }
    assert list(compute_urban_sample_point_count(None, inputs, None)) == []


# ---- intersection_count / intersections_per_sqkm --------------------


def _intersection_graph() -> Any:
    """A 4326 graph with one degree-4 node inside the test region (origin) and
    one degree-3 node far outside it."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:4326"
    # Inside cluster: centre (0) degree 4.
    inside = {
        0: (0.001, 0.001),
        1: (0.0015, 0.001),
        2: (0.0005, 0.001),
        3: (0.001, 0.0015),
        4: (0.001, 0.0005),
    }
    # Outside cluster: centre (10) degree 3, far away.
    outside = {10: (5.0, 5.0), 11: (5.001, 5.0), 12: (4.999, 5.0), 13: (5.0, 5.001)}
    for nid, (x, y) in {**inside, **outside}.items():
        graph.add_node(nid, x=x, y=y)
    for v in (1, 2, 3, 4):
        graph.add_edge(0, v, length=50.0)
    for v in (11, 12, 13):
        graph.add_edge(10, v, length=50.0)
    return graph


def test_intersection_count_clips_to_region(tmp_path: Path) -> None:
    graph = _intersection_graph()
    sentinel = _network_sentinel(graph, tmp_path)
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.002, 0.002),  # covers only the inside cluster
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    inputs = {"region": [region], "network": [sentinel]}
    # tolerance=None → degree≥3 flag (deterministic on a synthetic graph).
    params = IntersectionCountParams(intersection_count_tolerance_m=None)
    rows = list(compute_intersection_count(None, inputs, params))
    assert len(rows) == 1
    assert rows[0].feature_id == region.id
    assert rows[0].value == 1  # only the inside degree-4 node; outside excluded


def _boundary_intersection_inputs(tmp_path: Path) -> tuple[FeatureRow, dict[str, Any]]:
    """The inside degree-4 node and a degree-3 node exactly on the region's right
    edge, which is also the right edge of the one grid cell that covers the region."""
    graph = _intersection_graph()
    boundary = {
        20: (0.002, 0.0015),
        21: (0.0025, 0.0015),
        22: (0.0024, 0.0018),
        23: (0.0024, 0.0012),
    }
    for nid, (x, y) in boundary.items():
        graph.add_node(nid, x=x, y=y)
    for v in (21, 22, 23):
        graph.add_edge(20, v, length=50.0)
    sentinel = _network_sentinel(graph, tmp_path)
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.002, 0.002),  # node 20 sits on its right edge
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    cell = _feat("grid_cell", sg.box(0.0, 0.0, 0.002, 0.002))
    return region, {
        "region": [region],
        "network": [sentinel],
        "grid_cells": [cell],
        "cell_overlap": {region.id: {cell.id: 1.0}},
    }


def test_region_counts_an_intersection_on_its_boundary(tmp_path: Path) -> None:
    """``covers``: under the GHSCI method an intersection exactly on the region's
    boundary is in the region, as a custom area whose edge it is on counts it."""
    _, inputs = _boundary_intersection_inputs(tmp_path)
    params = IntersectionCountParams(intersection_count_tolerance_m=None)
    ctx = SimpleNamespace(
        methodology=resolve_methodology("legacy_v0"), shared_artifacts=None
    )
    (row,) = compute_intersection_count(ctx, inputs, params)
    assert row.value == 2  # the inside node and the one on the boundary


def test_legacy_v4_16_leaves_an_intersection_on_the_region_boundary_out(
    tmp_path: Path,
) -> None:
    """Legacy GHSCI 4.16 counts the cells touching the region, each with
    ``ST_Contains``: a node on the cell's edge is in no cell, as before."""
    _, inputs = _boundary_intersection_inputs(tmp_path)
    params = IntersectionCountParams(intersection_count_tolerance_m=None)
    ctx = SimpleNamespace(
        methodology=resolve_methodology("legacy_v4_16"), shared_artifacts=None
    )
    (row,) = compute_intersection_count(ctx, inputs, params)
    assert row.value == 1  # the inside degree-4 node only


def test_intersection_count_consolidates_cluster_centroids(tmp_path: Path) -> None:
    """With a real tolerance the covariate counts consolidated cluster CENTROID
    points inside the region (legacy semantics) — two nearby intersections are
    one intersection; disabling consolidation counts both."""
    from tests._support.network_graphs import two_centre_cluster_graph

    # Offset the cluster to (10, 10) so it sits inside the reprojected region.
    graph = two_centre_cluster_graph(origin=(10.0, 10.0))
    sentinel = _network_sentinel(graph, tmp_path)
    # 4326 region reprojected into the metric graph CRS by the covariate;
    # 0.002° ≈ 222 m at the equator → covers the whole cluster.
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.002, 0.002),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    inputs = {"region": [region], "network": [sentinel]}

    consolidated = list(
        compute_intersection_count(
            None, inputs, IntersectionCountParams(intersection_count_tolerance_m=12.0)
        )
    )
    assert consolidated[0].value == 1  # merged cluster → one centroid point

    degree_based = list(
        compute_intersection_count(
            None, inputs, IntersectionCountParams(intersection_count_tolerance_m=None)
        )
    )
    assert degree_based[0].value == 2  # both degree-≥3 centres count


def test_consolidated_region_count_never_builds_edge_routing_structures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default region covariate is a node-table operation, not routing."""
    from tests._support.network_graphs import two_centre_cluster_graph

    graph = two_centre_cluster_graph(origin=(10.0, 10.0))
    sentinel = _network_sentinel(graph, tmp_path)
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.002, 0.002),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )

    def refuse_routing(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("regional intersection count built the edge graph")

    monkeypatch.setattr(city_profile, "_routing_structures", refuse_routing)
    rows = list(
        compute_intersection_count(
            None,
            {"region": [region], "network": [sentinel]},
            IntersectionCountParams(intersection_count_tolerance_m=12.0),
        )
    )
    assert rows[0].value == 1


def test_intersections_per_sqkm_divides_by_region_area(tmp_path: Path) -> None:
    graph = _intersection_graph()
    sentinel = _network_sentinel(graph, tmp_path)
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.002, 0.002),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    from pyproj import Geod

    area_km2 = (
        abs(
            Geod(ellps="WGS84").geometry_area_perimeter(
                shapely.wkb.loads(bytes.fromhex(region.geometry_wkb_hex))
            )[0]
        )
        / 1_000_000.0
    )
    inputs = {"region": [region], "network": [sentinel]}
    params = IntersectionCountParams(intersection_count_tolerance_m=None)
    rows = list(compute_intersections_per_sqkm(None, inputs, params))
    assert len(rows) == 1
    assert rows[0].value == pytest.approx(1 / area_km2)
    assert math.isfinite(rows[0].value)


# ---- region_area_sqkm ------------------------------------------------


def test_region_area_sqkm_is_geodesic_area_of_unbuffered_region() -> None:
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.01, 0.01),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    expected = geodesic_area_km2(
        shapely.wkb.loads(bytes.fromhex(region.geometry_wkb_hex))
    )
    rows = list(compute_region_area_sqkm(None, {"region": [region]}, None))
    assert len(rows) == 1
    assert rows[0].feature_id == region.id
    assert rows[0].value == pytest.approx(expected)


# ---- region_population + the pop_per_sqkm invariant ------------------


def _pop_region_inputs() -> tuple[FeatureRow, dict[str, Any]]:
    """A region with one wholly-inside cell (1.0) and one boundary cell (0.3)."""
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.01, 0.01),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    inside, boundary = uuid4(), uuid4()
    inputs: dict[str, Any] = {
        "region": [region],
        "pop": {inside: 1000.0, boundary: 1000.0},
        "cell_overlap": {region.id: {inside: 1.0, boundary: 0.3}},
    }
    return region, inputs


def test_region_population_is_coverage_weighted_sum() -> None:
    region, inputs = _pop_region_inputs()
    rows = list(compute_region_population(_ctx(), inputs, None))
    assert len(rows) == 1
    assert rows[0].feature_id == region.id
    assert rows[0].value == pytest.approx(1000.0 * 1.0 + 1000.0 * 0.3)


def test_region_population_over_area_equals_pop_per_sqkm() -> None:
    """Load-bearing invariant: region_population / region_area_sqkm == pop_per_sqkm
    (all three share the coverage-weighted numerator)."""
    region, inputs = _pop_region_inputs()
    pop_total = list(compute_region_population(_ctx(), inputs, None))[0].value
    area = list(compute_region_area_sqkm(None, {"region": [region]}, None))[0].value
    density = list(compute_pop_per_sqkm(_ctx(), inputs, None))[0].value
    assert pop_total / area == pytest.approx(density)


def test_legacy_methodology_counts_border_cells_whole() -> None:
    """``legacy_v4_16`` reproduces legacy GHSCI's "Population estimate", which sums
    every cell that touches the region with all its people (``_04``). The other
    versions count a border cell's share inside the region."""
    region, inputs = _pop_region_inputs()  # 1000 people at 1.0, 1000 at 0.3
    area = list(compute_region_area_sqkm(None, {"region": [region]}, None))[0].value

    (legacy,) = compute_region_population(_ctx("legacy_v4_16"), inputs, None)
    (legacy_density,) = compute_pop_per_sqkm(_ctx("legacy_v4_16"), inputs, None)
    assert legacy.value == 2000.0
    # ... and, as legacy stores it, the density is a whole number.
    assert legacy_density.value == round(2000.0 / area)
    assert legacy_density.lineage_json["rounding"] == "whole_number_half_to_even"
    assert legacy.lineage_json["population_boundary_method"] == (
        "whole_cells_touching_region"
    )
    # The density is a ratio of stored results: its only lineage is the rounding.
    assert legacy_density.lineage_json == {"rounding": "whole_number_half_to_even"}
    for version in ("legacy_v0", "v1"):
        (share,) = compute_region_population(_ctx(version), inputs, None)
        (density,) = compute_pop_per_sqkm(_ctx(version), inputs, None)
        assert share.value == pytest.approx(1300.0)
        assert density.value == pytest.approx(1300.0 / area)
        assert "rounding" not in density.lineage_json


def test_whole_border_cells_count_a_touching_cell_whose_people_live_outside() -> None:
    """A cell is in the containment set because it touches the region (a positive
    area share), but its share of the region's population can be 0: its pixels
    put all its people outside. Legacy still counts such a cell whole."""
    region = _feat(
        "region", sg.box(0, 0, 0.01, 0.01), source_record_ref=REGION_SOURCE_RECORD_REF
    )
    inside, touching = uuid4(), uuid4()
    inputs: dict[str, Any] = {
        "region": [region],
        "pop": {inside: 1000.0, touching: 500.0},
        "cell_overlap": {region.id: {inside: 1.0, touching: 0.0}},
    }
    (legacy,) = compute_region_population(_ctx("legacy_v4_16"), inputs, None)
    (share,) = compute_region_population(_ctx("legacy_v0"), inputs, None)
    assert legacy.value == 1500.0
    assert share.value == 1000.0


def test_whole_border_cells_still_refuse_a_missing_population() -> None:
    """Counting a cell whole does not make its missing population zero."""
    region = _feat(
        "region", sg.box(0, 0, 0.01, 0.01), source_record_ref=REGION_SOURCE_RECORD_REF
    )
    present, removed = uuid4(), uuid4()
    inputs: dict[str, Any] = {
        "region": [region],
        "pop": {present: 600.0},
        "cell_overlap": {region.id: {present: 1.0, removed: 0.2}},
    }
    with pytest.raises(PreconditionFailedError, match="has no population"):
        list(compute_region_population(_ctx("legacy_v4_16"), inputs, None))


def test_region_population_emits_no_row_when_no_contained_cells() -> None:
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.01, 0.01),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    inputs = {"region": [region], "pop": {}, "cell_overlap": {}}
    assert list(compute_region_population(_ctx(), inputs, None)) == []


# ---- grid_sample_point_count ----------------------------------------


def test_grid_sample_point_count_emits_zero_for_empty_cells() -> None:
    """Every current cell yields a row; an empty cell (absent from the grouped dict)
    must emit ``0``, not be omitted."""
    full = _feat("grid_cell", sg.box(0.0, 0.0, 0.01, 0.01))
    empty = _feat("grid_cell", sg.box(0.01, 0.0, 0.02, 0.01))
    # Database aggregation returns only parents with at least one child.
    pts = {full.id: 3}
    inputs = {"cells": [full.id, empty.id], "pts": pts}
    batch = compute_grid_sample_point_count(None, inputs, None)
    rows = dict(zip(batch.feature_ids, batch.values, strict=True))
    assert rows == {full.id: 3, empty.id: 0}
