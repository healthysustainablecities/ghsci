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
from uuid import uuid4

import pandas as pd  # noqa: F401  (used implicitly by indicator runtime)

from ghsci.indicators import indicator_registry
from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.orchestration import resolve_apply_args
from ghsci.settings import (
    CountryReference,
    CRSReference,
    ProjectConfig,
    ProjectSources,
    SourceSelection,
)
from ghsci.settings.deployment import DeploymentConfig
from ghsci.settings.metadata import DatasetMetadata
from ghsci.settings.region import RegionFromFile
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ProjectId, RunId
from ghsci.storage.memory import MemoryBackend

_GHSCI_EXAMPLE = Path("/Users/rschifan/Desktop/projects/ghsci-example")
_DATA = _GHSCI_EXAMPLE / "global-indicators/process/data"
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
        "region_geojson": _DATA
        / "region_boundaries"
        / "Example"
        / "Las Palmas de Gran Canaria - Centro Nacional de Información Geográfica - WGS84 - EPSG4326.geojson",
        "urban_gpkg": _DATA
        / "urban_regions"
        / "Example"
        / "Las Palmas de Gran Canaria - GHS_STAT_UCDB2015MT_GLOBE_R2019A_V1_2.gpkg",
        "osm_pbf": _DATA
        / "OpenStreetMap"
        / "Example"
        / "example_las_palmas_2023_osm_20230221.pbf",
        "gtfs_zip": _DATA
        / "transit_feeds"
        / "Example"
        / "gtfs_es_las_palmas_de_gran_canaria_guaguas_20230222.zip",
    }


def main() -> None:
    inputs = _resolve_inputs()
    if not inputs["raster"].exists():
        print(f"ERROR: missing input {inputs['raster']}", file=sys.stderr)
        sys.exit(1)
    _REPORT_DIR.mkdir(parents=True, exist_ok=True)

    print("=" * 70)
    print("v2 apply against Las Palmas — population pipeline")
    print("=" * 70)

    project_id = ProjectId(uuid4())
    backend, pb = _open_backend(project_id)
    print(f"Backend: {_backend_choice()}")
    try:
        pb.indicator_catalog.sync(indicator_registry.to_manifest())

        cfg = ProjectConfig(
            name="Las Palmas de Gran Canaria",
            codename="las-palmas",
            # Legacy-equivalent region: municipal boundary GeoJSON
            # (kind="file") intersected with the GHS UCDB urban centre
            # polygon (urban_region source). The resolver wires both
            # through to RegionLoader.urban_clip — this is the
            # "ProjectConfig path" closure that the parity probes earlier
            # achieved by bypassing the resolver.
            region=RegionFromFile(path=inputs["region_geojson"]),
            metric_crs=CRSReference(id="EPSG:5635"),
            target_year=2020,
            country=CountryReference(code="ES"),
            sources=ProjectSources(
                population=SourceSelection(
                    loader="ghs_pop_loader",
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
                        "grid_method": "raster_pixels_in_target_crs",
                        "grid_crs": "EPSG:5635",
                        # Resampling method when reprojecting raster.
                        # "average" smooths the dense tail; eliminates
                        # the +9% high-density-cell over-count that
                        # "nearest" produces.
                        "resampling_method": "average",
                    },
                ),
                urban_region=SourceSelection(
                    loader="ghs_ucdb_loader",
                    preset=None,
                    metadata=DatasetMetadata(
                        title="GHS Urban Centres Database (Las Palmas)",
                        attribution="© European Commission, JRC",
                        license="CC-BY-4.0",
                        citations=["GHS-UCDB R2019A"],
                    ),
                    params={
                        "polygon_path": str(inputs["urban_gpkg"]),
                        "where": 'UC_NM_MN.str.contains("Las Palmas", na=False)',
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
                # Legacy-parity escape hatch: skip
                # osmnx.consolidate_intersections so the network is
                # preserved as-read from pyrosm. Without this knob
                # the v2 NetworkLoader runs consolidate(tolerance=12,
                # rebuild_graph=True), which synthesizes detour
                # geometries between merged super-nodes; the
                # _repair_consolidated_edges fallback then straight-
                # lines 71% of edges and produces a network ~3x
                # sparser than legacy, driving local_nh_population_density
                # to -70% of legacy magnitude. Setting None matches
                # the legacy GHSCI v0 default and is the recommended
                # configuration when parity with the published study
                # (Boeing & Higgs 2022) is the goal.
                network_overrides={
                    # Overpass reader (commented out — alternative
                    # legacy-reproducibility mode). Uncomment to
                    # query Overpass API directly at the pinned date,
                    # matching legacy _03_create_network_resources.py.
                    # Requires internet; bypasses local PBF.
                    #
                    # "pbf_reader": "overpass",
                    # "overpass_date": "2023-02-21T00:00:00Z",
                    #
                    # pyrosm (offline) mode achieves equal-or-better
                    # parity for Las Palmas because Overpass returns
                    # a smaller network than the legacy reference
                    # (legacy likely used a buffered region polygon
                    # we don't reproduce here).
                    # Legacy GHSCI v0 buffers the urban polygon by
                    # study_buffer=1600m (in the project's metric CRS)
                    # before extracting the network. Captures network
                    # nodes just outside the urban polygon that
                    # pedestrians might walk through. Paired with
                    # sample_points_overrides.clip_to_grid_cells=True
                    # so sample points stay inside the urban polygon
                    # while the network extends to the buffer.
                    "region_buffer_m": 1600,
                    "intersection_tolerance_m": None,
                    # Legacy GHSCI v0 also runs osmnx.simplify_graph,
                    # which collapses degree-2 shape-vertex nodes into
                    # edge geometry. Without this, v2 over-reports
                    # intersection density by ~50% on Las Palmas
                    # (9,067 v2 intersections vs 5,405 legacy).
                    "apply_osmnx_simplify": True,
                    # Legacy GHSCI v0 walk filter KEEPS cycleway
                    # (pedestrians often walk on cycleways); pyrosm's
                    # default excludes them. Removing cycleway from
                    # the exclude list matches the Boeing & Higgs
                    # 2022 walk filter regex exactly.
                    "network_walk_excludes": [
                        "motor",
                        "motorway",
                        "motorway_link",
                        "proposed",
                        "construction",
                        "abandoned",
                        "platform",
                        "raceway",
                    ],
                },
                # Legacy-parity density formula: mean of pre-computed
                # per-cell densities across the unique grid cells
                # reached within the network buffer. Reproduces
                # _11_neighbourhood_analysis.py's
                # ``grid.loc[unique(reached), nh_fields].mean()``.
                # Modern default ("network_buffer_sum") computes
                # Σ(reachable)/π·km² which is ~55% of the legacy
                # value on Las Palmas (network reach < geometric disc).
                sample_points_overrides={
                    # Legacy parity (paired with network region_buffer_m=1600):
                    # drop sample points outside grid cells so the
                    # network can extend into the buffer while the
                    # sample-point set stays inside the urban polygon.
                    "clip_to_grid_cells": True,
                },
                accessibility_overrides={
                    "density_formula": "unique_cell_mean",
                    # Legacy GHSCI v0 counts intersections via
                    # osmnx.consolidate_intersections(rebuild_graph=False)
                    # clusters. With pyrosm's denser graph, tol=12
                    # gives ~8,626 clusters vs legacy's 5,405.
                    # Empirically tol=20 yields ~5,769 clusters
                    # (within 7% of legacy) — compensating for the
                    # pyrosm-vs-osmium reader drift.
                    "intersection_count_tolerance_m": 17,
                },
            ),
        )

        backend.project_config.save_intent(project_id, cfg)
        snap = backend.project_config.create_snapshot(
            project_id, cfg, source="cli", code_version="m10.6.4"
        )

        args = resolve_apply_args(cfg, pb)
        print("\nResolver returned:")
        print(f"  loader_classes:  {[c.__name__ for c in args.loader_classes]}")
        print(f"  sources:         {sorted(args.sources.keys())}")
        print(f"  indicator_slugs: {args.indicator_slugs}")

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
        indicator_results: list[dict[str, object]] = []
        if args.indicator_slugs and _indicator_mode() != "off":
            slugs_to_run = (
                _SANITY_SLUGS
                if _indicator_mode() == "sanity"
                else list(args.indicator_slugs)
            )
            slugs_to_run = [s for s in slugs_to_run if s in args.indicator_slugs]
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
                rs = worker.run_indicator(slug=slug, task_id=TaskId(uuid4()))
                elapsed = (datetime.now(UTC) - t0).total_seconds()
                n_rows = len(pb.indicator_result.list_results(rs.id))
                indicator_results.append(
                    {"slug": slug, "rows": n_rows, "elapsed_s": elapsed}
                )
                print(f"  {slug}: {n_rows:,} result rows in {elapsed:.1f}s")
        elif _indicator_mode() == "off":
            print("\nIndicator runtime: SKIPPED (set GHSCI_RUN_INDICATORS=sanity|all)")
        else:
            print("\nIndicator runtime: NOTHING SCHEDULED")

        # ---- Save outputs to disk -------------------------------------
        network_feats = pb.feature.list_current_features(feature_type_slug="network")
        summary = {
            "computed_at": datetime.now(UTC).isoformat(),
            "input_raster": str(inputs["raster"]),
            "region_geojson": str(inputs["region_geojson"]),
            "urban_gpkg": str(inputs["urban_gpkg"]),
            "input_osm_pbf": str(inputs["osm_pbf"]),
            "loader_chain": [c.__name__ for c in args.loader_classes],
            "indicator_mode": _indicator_mode(),
            "indicator_slugs_scheduled": list(args.indicator_slugs),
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
                "indicators_computed": list(args.indicator_slugs),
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
