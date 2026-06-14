"""Run the v2 apply orchestrator against the real Las Palmas inputs and
write computed indicator results to ``reports/las_palmas/``.

Honest scope (M10.6.4 closure point):

The default resolver chain is ``[RegionLoader, RasterGridLoader]``,
which produces ``population_per_sqkm`` only. The other 44 indicators
(Family 1 access scores; Family 3 composites; Family 4 grid roll-ups;
Family 5 city roll-ups) require ``NetworkLoader``, ``OsmLoader``,
``GtfsLoader``, ``AccessibilityLoader``, ``SamplePointLoader`` chains
that the resolver doesn't currently wire end-to-end. Wiring them
through the resolver is the next milestone (M11+ accessibility).

This script runs **what's wired** against Las Palmas, dumps the
computed result to disk, and compares to the legacy reference value.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd  # noqa: F401  (used implicitly by indicator runtime)

from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins.accessibility import DESTINATION_CATEGORIES
from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.orchestration import resolve_apply_args
from ghsci.orchestration.resolver import resolve_indicator_run_args
from ghsci.settings import (
    CountryReference,
    CRSReference,
    IndicatorSettings,
    ProjectConfig,
    ProjectSources,
    SamplePointsConfig,
    SourceSelection,
    StreetNetworkConfig,
)
from ghsci.settings.deployment import DeploymentConfig
from ghsci.settings.metadata import DatasetMetadata
from ghsci.settings.region import RegionFromFile
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ProjectId, RunId
from ghsci.storage.memory import MemoryBackend

_LEGACY_CODE = Path("/Users/rschifan/Desktop/projects/global-indicators")
_DATA = _LEGACY_CODE / "process/data"
_REPORT_DIR = Path(__file__).resolve().parents[1] / "reports" / "las_palmas"

# Indicator-compute throttle.
# Modes:
#   "off"    — skip indicator compute entirely (loader chain verify only)
#   "sanity" — run a representative subset (one per family)
#   "all"    — run every scheduled slug — DEFAULT under DuckDB backend
_SANITY_SLUGS = [
    "population_per_sqkm",
    "local_nh_population_density",
    "sp_access_fresh_food_market_score",
    "sp_daily_living_score",
    "sp_walkability_index",
]


def _indicator_mode() -> str:
    # Default to "all" since the DuckDB backend has indexed lookups
    # and the 45-indicator sweep is tractable. MemoryBackend's O(N)
    # scan per query made "sanity" the only viable iteration mode
    # before M10.7-round-6.
    return os.environ.get("GHSCI_RUN_INDICATORS", "all")


def _backend_choice() -> str:
    """``GHSCI_BACKEND={duckdb,memory}`` — defaults to duckdb because
    MemoryBackend's list_current_observations is O(N) scan per query
    and the 45-indicator sweep is ~30x slower under it. memory mode
    is retained for unit-test parity."""
    return os.environ.get("GHSCI_BACKEND", "duckdb")


def _open_backend(project_id: ProjectId) -> tuple[object, object]:
    """Construct the chosen backend and open the project. Returns
    (backend, project_backend). DuckDB mode points at a per-script
    state dir under _REPORT_DIR/_db so re-runs reset by deleting
    that dir."""
    if _backend_choice() == "memory":
        backend = MemoryBackend()
        pb = backend.open_project_backend(project_id)
        return backend, pb
    db_dir = _REPORT_DIR / "_db"
    db_dir.mkdir(parents=True, exist_ok=True)
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(db_dir),
                "global_db_path": str(db_dir / "global.duckdb"),
                "project_db_dir": str(db_dir / "projects"),
            }
        }
    )
    backend = DuckdbBackend(deployment)
    pb = backend.open_project_backend(project_id)
    return backend, pb


def _resolve_inputs() -> dict[str, Path]:
    return {
        "raster": _DATA
        / "population_grids"
        / "Example"
        / "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17"
        / "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif",
        "urban_gpkg": _DATA
        / "urban_regions"
        / "Example"
        / "Las Palmas de Gran Canaria - GHS_STAT_UCDB2015MT_GLOBE_R2019A_V1_2.gpkg",
        # Legacy ``study_region_boundary`` (CNIG admin polygon). The legacy
        # analysis boundary ``urban_study_region`` = this ∩ the GHS-UCDB urban
        # polygon (``urban_intersection: true``) — see _build_urban_study_region.
        "study_boundary_geojson": _DATA
        / "region_boundaries"
        / "Example"
        / (
            "Las Palmas de Gran Canaria - Centro Nacional de Información "
            "Geográfica - WGS84 - EPSG4326.geojson"
        ),
        "osm_pbf": _DATA
        / "OpenStreetMap"
        / "Example"
        / "example_las_palmas_2023_osm_20230221.pbf",
        "gtfs_zip": _DATA
        / "transit_feeds"
        / "Example"
        / "gtfs_es_las_palmas_de_gran_canaria_guaguas_20230222.zip",
    }


def _legacy_indicator_overrides() -> dict[str, dict[str, Any]]:
    """Per-indicator legacy-parity overrides for every accessibility producer.
    Per-indicator-only (no master profile), so the family-wide knobs
    (``sample_point_snap`` etc.) are set on each producer slug."""
    distance = {
        "accessibility_distance_m": 500,
        "sample_point_snap": "two_node_interpolation",
    }
    density = {
        "density_formula": "unique_cell_mean",
        "intersection_count_tolerance_m": 17,
        "sample_point_snap": "two_node_interpolation",
    }
    overrides: dict[str, dict[str, Any]] = {
        d.producer_slug: dict(distance) for d in DESTINATION_CATEGORIES
    }
    for slug in ("sp_local_nh_avg_pop_density", "sp_local_nh_avg_intersection_density"):
        overrides[slug] = dict(density)
    return overrides


def _build_urban_study_region(inputs: dict[str, Path]) -> Path:
    """Reproduce legacy's ``urban_study_region`` = ``study_region_boundary`` (CNIG
    admin polygon) ∩ ``urban_region`` (GHS-UCDB urban centre, ``urban_query``
    filter), the boundary legacy clips the population grid + indicators to
    (``_01_create_study_region.py``'s ``ST_Intersection`` under
    ``urban_intersection: true``).

    v2's ``RegionFromFile`` is single-file + ``where`` (no two-source
    intersection), so we pre-intersect once here and point the region at the
    resulting single polygon — matching the v2 design intent (the region IS the
    precomputed urban_study_region; no separate clip step). Pointing at the raw
    GHS-UCDB polygon instead (111.6 km²) overshoots legacy's 63.0 km² boundary by
    1.77x, inflating the grid (8,143 vs 3,821 cells) and population (+25.8%)."""
    import geopandas as gpd

    urb = gpd.read_file(inputs["urban_gpkg"])
    # Legacy urban_query: UC_NM_MN=='Las Palmas de Gran Canaria' and CTR_MN_NM=='Spain'.
    if "UC_NM_MN" in urb.columns:
        urb = urb[urb["UC_NM_MN"] == "Las Palmas de Gran Canaria"]
    if "CTR_MN_NM" in urb.columns:
        urb = urb[urb["CTR_MN_NM"] == "Spain"]
    study = gpd.read_file(inputs["study_boundary_geojson"])

    urb_4326 = urb.to_crs("EPSG:4326")
    study_4326 = study.to_crs("EPSG:4326")
    urban_study = urb_4326.geometry.union_all().intersection(
        study_4326.geometry.union_all()
    )

    out_gdf = gpd.GeoDataFrame(
        {"name": ["Las Palmas de Gran Canaria"]},
        geometry=[urban_study],
        crs="EPSG:4326",
    )
    out_path = _REPORT_DIR / "urban_study_region.geojson"
    _REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out_gdf.to_file(out_path, driver="GeoJSON")
    # Report the area so the run log shows the boundary matches legacy's 62.99 km².
    area_km2 = out_gdf.to_crs("EPSG:5635").geometry.area.iloc[0] / 1e6
    print(f"urban_study_region = study ∩ urban: {area_km2:.2f} km² → {out_path}")
    return out_path


def _dump_sample_point_metrics(pb: Any, producer_result_sets: dict[str, Any]) -> None:
    """Write one wide CSV — one row per sample point with its lon/lat (EPSG:4326)
    and every produced ``sp_distance_*_m`` / ``sp_local_nh_avg_*`` value — for the
    end-to-end production-parity comparison against legacy's
    ``indicators_sample_points`` (spatial join, since ids don't align)."""
    if not producer_result_sets:
        return
    import shapely.wkb

    from ghsci.loaders.builtins._geo import reproject

    net = pb.feature.list_current_features(feature_type_slug="network")
    if not net:
        return
    net_crs = net[0].attributes_json.get("target_crs", "EPSG:3857")

    sps = pb.feature.list_current_features(feature_type_slug="sample_point")
    rows: dict[Any, dict[str, Any]] = {}
    for feat in sps:
        pt = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        lonlat = reproject(pt, src_crs=net_crs, dst_crs="EPSG:4326")
        rows[feat.id] = {
            "sample_point_id": str(feat.id),
            "lon": lonlat.x,
            "lat": lonlat.y,
        }

    for slug, rs_id in producer_result_sets.items():
        for r in pb.indicator_result.list_results(rs_id):
            row = rows.get(r.feature_id)
            if row is not None:
                row[slug] = r.value_numeric

    df = pd.DataFrame(list(rows.values()))
    out = _REPORT_DIR / "sample_point_metrics.csv"
    df.to_csv(out, index=False)
    print(f"Per-sample-point producer metrics: {out} ({len(df):,} rows)")


def main() -> None:
    inputs = _resolve_inputs()
    if not inputs["raster"].exists():
        print(f"ERROR: missing input {inputs['raster']}", file=sys.stderr)
        sys.exit(1)
    _REPORT_DIR.mkdir(parents=True, exist_ok=True)

    print("=" * 70)
    print("v2 apply against Las Palmas — population pipeline")
    print("=" * 70)

    # Legacy-equivalent analysis boundary (study ∩ urban), pre-intersected to a
    # single polygon for v2's single-file region.
    urban_study_region_path = _build_urban_study_region(inputs)

    project_id = ProjectId(uuid4())
    backend, pb = _open_backend(project_id)
    print(f"Backend: {_backend_choice()}")
    try:
        pb.indicator_catalog.sync(indicator_registry.to_manifest())

        cfg = ProjectConfig(
            name="Las Palmas de Gran Canaria",
            codename="las-palmas",
            # Legacy-equivalent region: the GHS-UCDB urban-centre polygon
            # IS the region (kind="file" + a where filter selecting Las
            # Palmas). Reproduces legacy v0's urban-intersection (~333,051
            # urban vs ~401,346 municipal) without a separate clip step —
            # the urban polygon is contained in the municipal boundary, so
            # using it directly is equivalent.
            # Legacy analysis boundary = urban_study_region = CNIG admin ∩
            # GHS-UCDB urban centre (62.99 km²), pre-intersected to a single
            # polygon (v2 RegionFromFile has no two-source intersection). Using
            # the raw GHS-UCDB polygon (111.6 km²) overshoots by 1.77x and
            # inflates the grid/population — see _build_urban_study_region.
            # buffer_m=1600 (legacy study_buffer) buffers the region for network
            # acquisition only; paired with sample_points.clip_to_grid_cells=True
            # so sample points stay inside the urban polygon.
            region=RegionFromFile(
                path=urban_study_region_path,
                buffer_m=1600,
            ),
            metric_crs=CRSReference(id="EPSG:5635"),
            target_year=2020,
            country=CountryReference(code="ES"),
            # Travel-mode + topology (typed section; replaces network_overrides).
            # intersection_tolerance_m=None skips osmnx.consolidate_intersections
            # so the network is preserved as-read from pyrosm — without it the
            # NetworkLoader consolidates (tol=12, rebuild_graph=True), synthesizes
            # detour geometries, and the repair fallback straight-lines ~71% of
            # edges, driving local_nh_population_density to -70% of legacy.
            street_network=StreetNetworkConfig(
                # Overpass (online) legacy-reproducibility mode — uncomment to
                # query Overpass at the pinned date (matches legacy
                # _03_create_network_resources.py); pyrosm (offline) achieves
                # equal-or-better Las Palmas parity, so it is the default.
                #   reader="overpass",
                #   overpass_date="2023-02-21T00:00:00Z",
                # simplify=True is the default; stated explicitly because
                # without osmnx.simplify_graph v2 over-reports intersection
                # density by ~50% on Las Palmas (9,067 vs 5,405).
                simplify=True,
                # Legacy walk filter KEEPS cycleway (pedestrians often walk on
                # cycleways); pyrosm's default excludes them. This list matches
                # the Boeing & Higgs 2022 walk filter regex exactly.
                edge_filter_overrides=[
                    "motor",
                    "motorway",
                    "motorway_link",
                    "proposed",
                    "construction",
                    "abandoned",
                    "platform",
                    "raceway",
                ],
            ),
            # Legacy parity (paired with region_buffer_m=1600): drop sample
            # points outside grid cells so the network can extend into the
            # buffer while the sample-point set stays inside the urban polygon.
            # dedup_coincident drops the duplicate junction points legacy removed
            # via DELETE … st_equals (_07_locate_origins_destinations.py).
            sample_points=SamplePointsConfig(
                clip_to_grid_cells=True, dedup_coincident=True
            ),
            # Per-indicator legacy-parity overrides (the indicator config surface,
            # separate from the loader sections above). Legacy: distances via
            # two-node interpolation capped at 500 m (setup_sp.create_full_nodes);
            # density = mean of per-cell densities over reached cells
            # (unique_cell_mean) with intersections consolidated at tol≈17 (pyrosm
            # denser graph yields ~5,769 clusters ≈ legacy 5,405). Built per slug
            # because there is no project-level master profile.
            indicators=IndicatorSettings(overrides=_legacy_indicator_overrides()),
            sources=ProjectSources(
                population=SourceSelection(
                    loader="raster_grid_loader",
                    preset="ghs_pop_2023a",
                    params={
                        "source_path": str(inputs["raster"]),
                        "validate_as_cog": False,
                        # Legacy GHS-POP semantics — sub-1% match to legacy
                        # 315,122 grid total verified earlier in the session
                        # (96.3% per-cell exact match).
                        "pixel_inclusion": "centroid",
                        "round_value": True,
                        "min_value_threshold": 1.0,
                        # Legacy GHSCI v0 grid construction. Three
                        # selectable methods (see docs/architecture/
                        # LEGACY_PARITY_CONFIGURATION.md):
                        #
                        # - "raster_pixels" (modern): pixels-as-cells
                        #   in raster's native CRS (Mollweide).
                        # - "metric_regular" (best for Las Palmas
                        #   overall parity): build fishnet in metric
                        #   CRS, area-weight pixels into it. Trade-off:
                        #   better balance across pop + intersection
                        #   indicators.
                        # - "raster_pixels_in_target_crs": reproject
                        #   raster → vectorize. Best for intersection-
                        #   only parity but degrades pop_walkability
                        #   (run 31 measured pop_walkability at -26%
                        #   vs metric_regular's -3.6%).
                        "grid_method": "metric_regular",
                        "grid_size_m": 100.0,
                        "grid_crs": "EPSG:5635",
                    },
                ),
                # M10.7.1: OSM PBF -> NetworkLoader chain. When set, the
                # resolver extends loader_classes with [OsmLoader,
                # NetworkLoader] and unlocks Family-2 intersection-density
                # indicators. NetworkLoader's pyrosm read of Las Palmas
                # takes ~30-60s; subsequent slices wire SamplePointLoader
                # + AccessibilityLoader (Family 1) and GtfsLoader
                # (Family 1 PT-frequency variants).
                osm=SourceSelection(
                    loader="osm_loader",
                    preset=None,
                    metadata=DatasetMetadata(
                        title="OpenStreetMap PBF (Las Palmas, 2023)",
                        attribution="© OpenStreetMap contributors",
                        license="ODbL",
                        citations=["OpenStreetMap"],
                    ),
                    params={"source_path": str(inputs["osm_pbf"])},
                ),
                gtfs=[
                    SourceSelection(
                        loader="gtfs_loader",
                        preset=None,
                        metadata=DatasetMetadata(
                            title="Guaguas GTFS feed (Las Palmas, 2023-02-22)",
                            attribution="Guaguas Municipales",
                            license="Unknown",
                            citations=["Guaguas Municipales GTFS feed, 2023-02-22"],
                        ),
                        params={
                            "source_path": str(inputs["gtfs_zip"]),
                            # Wed mid-service-period per the legacy
                            # _parameters.yml (start_date 20230405,
                            # end_date 20230605); picking a typical
                            # midweek date inside that window.
                            "representative_date": "20230503",
                            # Match legacy paper's bit-exact parity
                            # threshold (Boeing & Higgs 2022).
                            "threshold_class": "frequent_30",
                            "legacy_no_direction_split": True,
                        },
                    ),
                ],
            ),
        )

        backend.project_config.save_intent(project_id, cfg)
        snap = backend.project_config.create_snapshot(
            project_id, cfg, source="cli", code_version="m10.6.4"
        )

        args = resolve_apply_args(cfg, pb)
        print("\nResolver returned (apply is ingest-only):")
        print(f"  loader_classes:  {[c.__name__ for c in args.loader_classes]}")
        print(f"  sources:         {sorted(args.sources.keys())}")

        # Run the loader chain through the runner (the same code path the
        # orchestrator drives — without the run/task bookkeeping).
        runner = LoaderRunner(
            project_backend=pb,
            project_id=project_id,
            config_snapshot_id=snap.id,
            orchestrator_run_id=RunId(uuid4()),
            scratch_dir=_REPORT_DIR / "_scratch",
            # NetworkLoader pickles the routable graph here. Outside
            # _scratch so a TTL-cleaner doesn't sweep it.
            artifact_dir=_REPORT_DIR / "_artifacts" / str(project_id),
            registry=loader_registry,
        )
        print("\nRunning loader chain ...")
        t0 = datetime.now(UTC)
        runner.run(
            args.loader_classes,
            sources=args.sources,
            params_by_role=args.params_by_role,
        )
        elapsed = (datetime.now(UTC) - t0).total_seconds()
        print(f"  loader chain: {elapsed:.1f}s")

        # Inspect the curated state.
        region_feats = pb.feature.list_current_features(feature_type_slug="region")
        grid_feats = pb.feature.list_current_features(feature_type_slug="grid_cell")
        print("\nCurated features:")
        print(f"  region:    {len(region_feats)}")
        print(f"  grid_cell: {len(grid_feats):,}")

        pop_obs = pb.observation.list_current_observations(
            attribute_key="population_total",
            feature_type_slug="grid_cell",
        )
        pop_total = sum(int(round(o.value_numeric)) for o in pop_obs)
        print("\nPopulation observations:")
        print(f"  count:                  {len(pop_obs):,}")
        print(f"  total (sum of pixels):  {pop_total:,}")

        # Indicator compute is gated by ``--indicators`` because running
        # 45 indicators sequentially against MemoryBackend (no indexes,
        # O(N) scans) takes ~45 minutes on a Las-Palmas-sized region.
        # The full sweep belongs in M10.7.6; iteration during M10.7.2/.3
        # uses a representative subset (--indicators=sanity) to verify the
        # loader chain wiring without paying that cost.
        # Indicator-only planning is a separate resolver pass that probes the
        # prior ingest's state (features/observations/result-sets) and maps the
        # typed accessibility config onto producer params (params_by_slug). The
        # apply resolver (resolve_apply_args) is ingest-only and threads no
        # indicator params — so the accessibility producers MUST run via this
        # path to honour density_formula / sample_point_snap / cutoff etc.
        ind_args = resolve_indicator_run_args(cfg, pb)
        print("\nIndicator-run resolver:")
        print(f"  indicator_slugs: {len(ind_args.indicator_slugs)} scheduled")
        print(f"  params_by_slug:  {sorted(ind_args.params_by_slug)}")

        indicator_results: list[dict[str, object]] = []
        # result_set id per producer slug, for the per-sample-point dump below.
        producer_result_sets: dict[str, Any] = {}
        if ind_args.indicator_slugs and _indicator_mode() != "off":
            slugs_to_run = (
                _SANITY_SLUGS
                if _indicator_mode() == "sanity"
                else list(ind_args.indicator_slugs)
            )
            slugs_to_run = [s for s in slugs_to_run if s in ind_args.indicator_slugs]
            print(f"\nIndicator runtime: {_indicator_mode()} mode — {slugs_to_run}")
            from ghsci.indicators import IndicatorWorker
            from ghsci.storage.ids import TaskId

            worker = IndicatorWorker(
                project_backend=pb,
                project_id=project_id,
                config_snapshot_id=snap.id,
                registry=indicator_registry,
                scratch_dir=_REPORT_DIR / "_indicator_scratch",
            )
            for slug in slugs_to_run:
                t0 = datetime.now(UTC)
                rs = worker.run_indicator(
                    slug=slug,
                    task_id=TaskId(uuid4()),
                    network_mode=ind_args.network_mode,
                    parameters_json=ind_args.params_by_slug.get(slug),
                )
                elapsed = (datetime.now(UTC) - t0).total_seconds()
                n_rows = len(pb.indicator_result.list_results(rs.id))
                if slug.startswith("sp_distance_") or slug.startswith(
                    "sp_local_nh_avg_"
                ):
                    producer_result_sets[slug] = rs.id
                indicator_results.append(
                    {"slug": slug, "rows": n_rows, "elapsed_s": elapsed}
                )
                print(f"  {slug}: {n_rows:,} result rows in {elapsed:.1f}s")
            _dump_sample_point_metrics(pb, producer_result_sets)
        elif _indicator_mode() == "off":
            print("\nIndicator runtime: SKIPPED (set GHSCI_RUN_INDICATORS=sanity|all)")
        else:
            print("\nIndicator runtime: NOTHING SCHEDULED")

        # ---- Save outputs to disk -------------------------------------
        network_feats = pb.feature.list_current_features(feature_type_slug="network")
        summary = {
            "computed_at": datetime.now(UTC).isoformat(),
            "input_raster": str(inputs["raster"]),
            "region_gpkg": str(inputs["urban_gpkg"]),
            "input_osm_pbf": str(inputs["osm_pbf"]),
            "loader_chain": [c.__name__ for c in args.loader_classes],
            "indicator_mode": _indicator_mode(),
            "indicator_slugs_scheduled": list(ind_args.indicator_slugs),
            "indicator_results": indicator_results,
            "results": {
                "region_features": len(region_feats),
                "grid_cell_features": len(grid_feats),
                "network_sentinel_features": len(network_feats),
                "population_observations": len(pop_obs),
                "population_total": pop_total,
            },
            "legacy_reference": {
                "region_population_estimate": 333_051,  # urban-intersected raster sum
                "grid_pop_sum": 315_122,  # sum of legacy's published per-cell pop_est
            },
            "comparison": {
                "v2_vs_legacy_region": {
                    "delta": pop_total - 333_051,
                    "delta_pct": (pop_total - 333_051) / 333_051 * 100,
                },
                "v2_vs_legacy_grid": {
                    "delta": pop_total - 315_122,
                    "delta_pct": (pop_total - 315_122) / 315_122 * 100,
                },
            },
            "honest_scope": {
                "indicators_computed": list(ind_args.indicator_slugs),
                "indicators_NOT_computed": (
                    "After M10.7.1 the chain runs RegionLoader -> "
                    "RasterGridLoader -> OsmLoader -> NetworkLoader and "
                    "produces the routable network sentinel. Family-2 "
                    "intersection-density indicators don't auto-schedule "
                    "yet because they need SamplePointLoader + "
                    "AccessibilityLoader (M10.7.2). Family 1 / 3 / 4 / 5 "
                    "follow in slices .2 - .5."
                ),
            },
        }
        summary_path = _REPORT_DIR / "summary.json"
        summary_path.write_text(json.dumps(summary, indent=2))
        print(f"\nSummary written to {summary_path}")

        # Per-cell observations as CSV for inspection
        if pop_obs:
            rows = [
                {
                    "feature_id": str(o.feature_id),
                    "value": o.value_numeric,
                    "attribute_key": o.attribute_key,
                    "unit": o.unit,
                }
                for o in pop_obs
            ]
            df = pd.DataFrame(rows)
            csv_path = _REPORT_DIR / "population_observations.csv"
            df.to_csv(csv_path, index=False)
            print(f"Per-cell pop observations: {csv_path}")

        print("\n" + "=" * 70)
        print(f"Final v2 population total: {pop_total:,}")
        print("Legacy region estimate:    333,051")
        print("Legacy grid sum:           315,122")
        print(
            f"v2 vs legacy region:       {pop_total - 333_051:+,} "
            f"({(pop_total - 333_051) / 333_051 * 100:+.2f}%)"
        )
        print(
            f"v2 vs legacy grid:         {pop_total - 315_122:+,} "
            f"({(pop_total - 315_122) / 315_122 * 100:+.2f}%)"
        )
        print("=" * 70)
    finally:
        # Explicit close so DuckDB checkpoints the WAL. Without this
        # the script exits 0 but leaves the WAL in a state that fails
        # to replay on the next open ("Calling DatabaseManager::
        # GetDefaultDatabase with no default database set"). The
        # backend's __del__ safety-net is unreliable at interpreter
        # shutdown because GC ordering vs. the C extension teardown
        # is not guaranteed.
        if hasattr(backend, "close"):
            backend.close()


if __name__ == "__main__":
    main()
