#!/usr/bin/env python3
"""S2-0 spike: can a columnar engine reproduce the legacy fold bit for bit, and how fast?

Throwaway-quality exploration for ``~/.claude/plans/what-do-you-suggest-snoopy-beaver.md`` (Stage 2).
It runs the OSMnx/networkx fold (the oracle, ``NetworkLoader._build_graph`` +
``write_network_parquet(highway=True)``) and the engine in ``columnar_fold_spike_engine`` on the same
inputs, and compares the written tables and ``legacy_network_sha256``.

    PYTHONPATH=src <venv>/bin/python scripts/columnar_fold_spike.py lp oracle|engine|both [--simplify 0]

Cities are named in ``CITIES``; paths are the parity workspace's and the local ghsci data directory.
"""

from __future__ import annotations

import argparse
import json
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import geopandas as gpd
import shapely
import shapely.wkb

PARITY = Path.home() / "Desktop/projects/ghsci-legacy-parity"
LP_RUN = PARITY / "ghsci-run-s13b-v4-5167cec3"
LONDON_PBF = Path(
    "/Users/rschifan/Desktop/projects/ghsci/data/artifacts/055d926f-6fdb-4620-8f59-8847b8f12d30"
    "/osm/prepared/7fde81d7e356787f/0395f623-857e-4967-bd2d-6c9c7b2741a0/prepared.osm.pbf"
)
DSN = "postgresql://rschifan@127.0.0.1:5432/ghsci_local"
LONDON_PROJECT = "055d926f-6fdb-4620-8f59-8847b8f12d30"

T0 = time.perf_counter()


def mark(step: str, **extra: Any) -> None:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # bytes on macOS
    print(
        json.dumps(
            {
                "t": round(time.perf_counter() - T0, 2),
                "step": step,
                "peak_gib": round(peak / 2**30, 2),
                **extra,
            }
        ),
        flush=True,
    )


def city_inputs(city: str) -> dict[str, Any]:
    """PBF, buffered region (EPSG:4326, as the loader sees it) and metric CRS."""
    if city == "lp":
        gdf = gpd.read_file(
            LP_RUN / "uploads/urban_study_region_ES_Las_Palmas_2025_5635.gpkg",
            layer="urban_study_region",
        )
        metric = "EPSG:5635"
        # legacy_v4_16: 1600 m buffer with PostGIS's 8 segments per quarter circle
        buffered = gdf.to_crs(metric).geometry.union_all().buffer(1600, quad_segs=8)
        region = gpd.GeoSeries([buffered], crs=metric).to_crs(4326).iloc[0]
        return {
            "pbf": LP_RUN / "uploads/las_palmas-260728.osm.pbf",
            "region": region,
            "target_crs": metric,
        }
    if city == "olo":
        run = PARITY / "ghsci-run-c2-raw-5167cec3"
        metric = "EPSG:32633"
        gdf = gpd.read_file(run / "uploads/olomouc_municipality.geojson")
        buffered = gdf.to_crs(metric).geometry.union_all().buffer(1600, quad_segs=8)
        return {
            "pbf": run / "uploads/olomouc-261011-complete.osm.pbf",
            "region": gpd.GeoSeries([buffered], crs=metric).to_crs(4326).iloc[0],
            "target_crs": metric,
        }
    if city == "london":
        wkb = subprocess.check_output(  # noqa: S603 - fixed argument list, local psql
            [
                shutil.which("psql") or "psql",
                DSN,
                "-At",
                "-c",
                "select ST_AsHEXEWKB(geometry) from ghsci_curated.feature where "  # noqa: S608
                f"project_id='{LONDON_PROJECT}' and source_record_ref="
                "'project_region_buffered' and is_current",
            ],
            text=True,
        ).strip()
        from ghsci.roi._geometry import resolve_metric_crs

        region = shapely.wkb.loads(bytes.fromhex(wkb))
        return {
            "pbf": LONDON_PBF,
            "region": region,
            "target_crs": resolve_metric_crs(region, None),
            # the prepared PBF carries no header bounds; the loader passes its manifest's
            "bounds": (
                -0.540561523661108,
                51.26794191814215,
                0.3642034936448742,
                51.71074671198893,
            ),
        }
    raise SystemExit(f"unknown city {city!r}")


def run_oracle(
    inp: dict[str, Any], options: dict[str, Any], work: Path
) -> dict[str, Any]:
    from ghsci.loaders.builtins import network as net
    from ghsci.loaders.builtins._legacy_network import legacy_network_sha256
    from ghsci.spatial.network_io import write_network_parquet

    params = net.NetworkLoaderParams(
        feature_type_id="network",
        builder_backend="legacy_osmnx_xml",
        apply_osmnx_simplify=options["simplify"],
        retain_all=options["retain_all"],
        connection_threshold=options["connection_threshold"],
        target_crs=inp["target_crs"],
        legacy_fold=net.LegacyFoldSpec(dangle_prune_m=options["dangle_prune_m"]),
    )
    report: dict[str, int] = {}
    mark("oracle_start")
    graph, _ = net.NetworkLoader()._build_graph(
        pbf_path=inp["pbf"],
        region_polygon=inp["region"],
        params=params,
        target_crs=inp["target_crs"],
        work_dir=work / "oracle",
        fold_report=report,
        source_metadata=(
            net.PbfMetadata(bounds=inp["bounds"], replication_timestamp=None)
            if "bounds" in inp
            else None
        ),
    )
    mark("oracle_graph", nodes=graph.number_of_nodes(), edges=graph.number_of_edges())
    nodes, edges = write_network_parquet(
        graph,
        work / "oracle_nodes.parquet",
        work / "oracle_edges.parquet",
        highway=True,
    )
    sha = legacy_network_sha256(nodes, edges)
    mark("oracle_done", sha=sha, fold_report=report)
    return {"nodes": nodes, "edges": edges, "sha": sha, "report": report}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("city")
    parser.add_argument("what", choices=["oracle", "engine", "both"])
    parser.add_argument("--simplify", type=int, default=1)
    parser.add_argument("--retain-all", type=int, default=0)
    parser.add_argument("--threshold", type=int, default=0)
    parser.add_argument("--prune", type=float, default=15.0)
    parser.add_argument(
        "--work", default=str(Path(tempfile.gettempdir()) / "columnar_fold_spike")
    )
    args = parser.parse_args()
    options = {
        "simplify": bool(args.simplify),
        "retain_all": bool(args.retain_all),
        "connection_threshold": args.threshold or None,
        "dangle_prune_m": args.prune or None,
    }
    work = Path(args.work) / args.city
    work.mkdir(parents=True, exist_ok=True)
    inp = city_inputs(args.city)
    mark("inputs", pbf=inp["pbf"].name, crs=inp["target_crs"], options=options)
    results = {}
    if args.what in ("oracle", "both"):
        results["oracle"] = run_oracle(inp, options, work)
    if args.what in ("engine", "both"):
        from columnar_fold_spike_engine import run_engine

        results["engine"] = run_engine(inp, options, work, mark)
    if len(results) == 2:
        from columnar_fold_spike_engine import compare_tables

        compare_tables(results["oracle"], results["engine"], mark)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
