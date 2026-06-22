"""Harness checks for the Las Palmas parity scaffolding.

These tests verify the fixtures resolve the legacy checkouts
(global-indicators code + ghsci-example reference outputs)
correctly, every required input + reference output exists, the
loaders produce DataFrames of the expected shape, and that v2 can
ingest a real legacy input (the RegionLoader urban-centre smoke).
They make **no** v2-vs-legacy equality claim — that's the
``parity`` marker; these are the ``parity_harness`` prerequisites.
A red here means the harness/reference data or a real-input ingest
broke, not a parity regression.

Run with::

    pytest -m parity_harness tests/parity/test_las_palmas_harness_smoke.py -v
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.parity_harness


# ---- Inputs --------------------------------------------------------


def test_las_palmas_inputs_resolve(las_palmas_inputs):
    """All 4 input files exist + are non-empty."""
    inputs = las_palmas_inputs
    for path in (
        inputs.osm_pbf,
        inputs.population_raster_tif,
        inputs.gtfs_zip,
        inputs.region_gpkg,
    ):
        assert path.exists(), f"missing: {path}"
        assert path.stat().st_size > 0, f"empty: {path}"


def test_las_palmas_bbox_covers_canary_islands(las_palmas_inputs):
    """Sanity: the hardcoded bbox is in the right hemisphere for
    Las Palmas de Gran Canaria (Canary Islands, Spain).

    Catches a typo in the bbox constant — Las Palmas is at roughly
    28°N, 15°W. Without this, a degree-sign error silently
    breaks every downstream test by aligning v2 against the wrong
    region.
    """
    minx, miny, maxx, maxy = las_palmas_inputs.bbox_epsg4326
    # Longitude in -16..-15 (Canary Islands)
    assert -16.0 < minx < maxx < -15.0
    # Latitude in 27..29 (Canary Islands)
    assert 27.0 < miny < maxy < 29.0


# ---- Reference outputs --------------------------------------------


def test_las_palmas_reference_outputs_resolve(las_palmas_reference):
    """All 3 critical reference files exist."""
    refs = las_palmas_reference
    for path in (
        refs.indicators_region_csv,
        refs.indicators_grid_csv,
        refs.buffer_gpkg,
    ):
        assert path.exists()
        assert path.stat().st_size > 0


# ---- Loaders -------------------------------------------------------


def test_load_legacy_sample_points_has_expected_shape(legacy_sample_points):
    """Per the audit: 33,613 rows × 25+ columns. Spot-check the
    indicator columns we'll be comparing."""
    df = legacy_sample_points
    assert len(df) == 33613, f"expected 33613 sample points, got {len(df)}"
    expected_columns = {
        "sp_access_fresh_food_market_score",
        "sp_access_convenience_score",
        "sp_access_pt_osm_any_score",
        "sp_access_public_open_space_any_score",
        "sp_access_public_open_space_large_score",
        "sp_access_pt_gtfs_any_score",
        "sp_access_pt_gtfs_freq_30_score",
        "sp_access_pt_gtfs_freq_20_score",
        "sp_access_pt_any_score",
        "sp_local_nh_avg_pop_density",
        "sp_local_nh_avg_intersection_density",
        "sp_daily_living_score",
        "sp_walkability_index",
    }
    missing = expected_columns - set(df.columns)
    assert not missing, f"reference missing columns: {missing}"


def test_load_legacy_sample_points_uses_binary_access_scores(legacy_sample_points):
    """Reconfirm the audit: legacy access scores are binary (0/1).
    This is the single most important fact about legacy parity —
    if it ever changes, the published ``binary`` access-score default needs
    revisiting."""
    df = legacy_sample_points
    for col in (
        "sp_access_fresh_food_market_score",
        "sp_access_convenience_score",
        "sp_access_pt_any_score",
    ):
        unique = set(df[col].dropna().unique())
        assert unique <= {
            0.0,
            1.0,
        }, f"{col} should be binary 0/1 in legacy; got {sorted(unique)[:5]}"


def test_load_legacy_sample_points_daily_living_in_0_to_3(legacy_sample_points):
    """Legacy daily_living = sum of 3 binary scores → integer 0-3."""
    df = legacy_sample_points
    unique = set(df["sp_daily_living_score"].dropna().unique())
    assert unique <= {0.0, 1.0, 2.0, 3.0}, (
        f"sp_daily_living_score should be integer 0-3 in legacy; "
        f"got {sorted(unique)[:5]}"
    )


def test_load_legacy_grid_indicators_has_expected_shape(legacy_grid_indicators):
    """Per the audit: 3,821 grid cells × 21 columns."""
    df = legacy_grid_indicators
    assert len(df) == 3821
    expected_columns = {
        "pct_access_500m_fresh_food_market_score",
        "pct_access_500m_convenience_score",
        "pct_access_500m_pt_any_score",
        "pct_access_500m_public_open_space_any_score",
        "local_nh_population_density",
        "local_nh_intersection_density",
        "local_walkability",
    }
    missing = expected_columns - set(df.columns)
    assert not missing


def test_load_legacy_grid_pct_access_in_percent(legacy_grid_indicators):
    """Legacy pct_access_* columns are scaled by ×100 → range
    [0, 100]. This is what M10.6.1's grid_aggregations_legacy
    kernel reproduces."""
    df = legacy_grid_indicators
    for col in (
        "pct_access_500m_fresh_food_market_score",
        "pct_access_500m_convenience_score",
        "pct_access_500m_pt_any_score",
    ):
        # Some values can be NaN (cells with no SPs); ignore those.
        finite = df[col].dropna()
        if finite.empty:
            continue
        max_v = finite.max()
        # If still in [0,1] something's wrong — this would mean
        # the legacy CSV is in score units, not percent.
        assert max_v > 1.0, (
            f"{col} max={max_v}; expected percent (>1) but got score-like (<=1)"
        )
        assert max_v <= 100.0


def test_load_legacy_region_indicators_has_expected_columns(
    legacy_region_indicators,
):
    """Region-level row carries Family 5 outputs (population-
    weighted means) + city covariates."""
    row = legacy_region_indicators
    for col in (
        "pop_pct_access_500m_fresh_food_market_score",
        "pop_pct_access_500m_pt_any_score",
        "pop_walkability",
        "pop_nh_pop_density",
        "pop_nh_intersection_density",
        "Population estimate",
        "Area (sqkm)",
    ):
        assert col in row.index, f"missing region column: {col!r}"


# ---- Intermediate spatial artifact loaders ------------------------


def test_load_legacy_network_nodes(las_palmas_reference):
    """Legacy nodes layer should have ~14,617 rows per the audit."""
    from tests.parity.conftest import load_legacy_intermediate_layer

    nodes = load_legacy_intermediate_layer(las_palmas_reference, "nodes")
    assert 14000 < len(nodes) < 15000, f"unexpected node count: {len(nodes)}"


def test_load_legacy_network_edges(las_palmas_reference):
    """Legacy edges layer should have ~20,739 rows per the audit."""
    from tests.parity.conftest import load_legacy_intermediate_layer

    edges = load_legacy_intermediate_layer(las_palmas_reference, "edges")
    assert 20000 < len(edges) < 22000, f"unexpected edge count: {len(edges)}"


def test_load_legacy_intersections_12m(las_palmas_reference):
    """Legacy intersections after 12m cleanup: ~7,126 per the audit."""
    from tests.parity.conftest import load_legacy_intermediate_layer

    inter = load_legacy_intermediate_layer(
        las_palmas_reference, "intersections_osmnx_12m"
    )
    assert 7000 < len(inter) < 7500, f"unexpected intersection count: {len(inter)}"


def test_load_legacy_destinations(las_palmas_reference):
    """Legacy POIs total: ~2,214 per the audit."""
    from tests.parity.conftest import load_legacy_intermediate_layer

    dests = load_legacy_intermediate_layer(las_palmas_reference, "destinations")
    assert 2000 < len(dests) < 2500


def test_load_legacy_aos_public(las_palmas_reference):
    """Legacy public-AOS count: ~733 per the audit."""
    from tests.parity.conftest import load_legacy_intermediate_layer

    aos = load_legacy_intermediate_layer(las_palmas_reference, "aos_public")
    assert 700 < len(aos) < 800


def test_load_legacy_pt_stops_headway(las_palmas_reference):
    """Legacy GTFS-derived stops with headway: ~792 per the audit."""
    from tests.parity.conftest import load_legacy_intermediate_layer

    stops = load_legacy_intermediate_layer(las_palmas_reference, "pt_stops_headway")
    assert 700 < len(stops) < 900


# ---- v2 ingest-of-real-legacy-input smoke ------------------------


def test_region_loader_urban_centre_via_file(las_palmas_inputs, tmp_path):
    """Harness smoke: v2 RegionLoader ingests the real legacy GHS-UCDB input via
    a ``where`` filter and emits a sensible urban-centre polygon (the urban
    polygon IS the region, no separate clip step). This is NOT a parity
    comparison — it asserts no legacy answer-key value, only that the v2 loader
    chain (config → file-read → reproject → emit) handles the real legacy input.

    The ``where`` uses exact equality, matching legacy v0's OGR ``-where`` filter
    (``example_ES_Las_Palmas_2023.yml`` ``UC_NM_MN=='Las Palmas de Gran Canaria'``).
    """
    from datetime import UTC, datetime
    from uuid import uuid4

    import shapely.wkb
    from shapely.geometry import Point, box

    from ghsci.loaders.builtins.region import (
        REGION_SOURCE_RECORD_REF,
        RegionLoader,
        RegionLoaderParams,
    )
    from ghsci.loaders.types import LoaderContext
    from ghsci.roi import FileSpec
    from ghsci.storage.ids import (
        ConfigSnapshotId,
        DataSourceId,
        IngestionRunId,
        ProjectId,
    )

    bbox_lonmin, bbox_latmin, bbox_lonmax, bbox_latmax = las_palmas_inputs.bbox_epsg4326

    p = RegionLoaderParams(
        kind="file",
        feature_type_id=str(uuid4()),
        file=FileSpec(
            path=str(las_palmas_inputs.region_gpkg),
            where='UC_NM_MN == "Las Palmas de Gran Canaria"',
        ),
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
        artifact_dir=tmp_path / "art",
        params=p.model_dump(),
        started_at=datetime.now(UTC),
    )

    batch = RegionLoader().derive(ctx, upstreams={})
    # The default buffer_m (legacy 1600 m study buffer) emits the analysis
    # region PLUS a buffered acquisition region; the urban-centre assertions
    # below are about the (unbuffered) analysis region.
    [feat] = [
        f for f in batch.features if f.source_record_ref == REGION_SOURCE_RECORD_REF
    ]
    region_geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))

    # The urban polygon is non-empty, smaller than the municipal bbox, and
    # contains the Las Palmas city centre (28.124°N, -15.43°W).
    bbox_polygon = box(bbox_lonmin, bbox_latmin, bbox_lonmax, bbox_latmax)
    assert not region_geom.is_empty
    assert region_geom.area < bbox_polygon.area
    assert region_geom.contains(Point(-15.43, 28.124))

    # Provenance lands in attributes_json.
    assert feat.attributes_json["path"] == str(las_palmas_inputs.region_gpkg)
    assert "Las Palmas" in feat.attributes_json["where"]
