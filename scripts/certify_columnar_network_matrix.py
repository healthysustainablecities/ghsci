#!/usr/bin/env python3
"""Certify legacy and columnar network builders on SHA-pinned city fixtures.

Each backend/run executes in a fresh subprocess. The report gates exact
persisted scientific content, deterministic columnar bytes, p95 speedup, peak
RSS, spill volume, input hashes, and required fixture classifications. It never
downloads data and never changes the production backend default.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import resource
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast

import psutil
from shapely.geometry import shape

ROOT = Path(__file__).resolve().parents[1]
BACKENDS = ("legacy_osmnx_xml", "columnar_v1")
IMPLEMENTATION_PATHS = (
    "scripts/certify_columnar_network_matrix.py",
    "src/ghsci/loaders/builtins/network.py",
    "src/ghsci/loaders/builtins/network_profiles.py",
    "src/ghsci/loaders/builtins/osm_network_extract.py",
    "src/ghsci/spatial/columnar_network.py",
    "src/ghsci/spatial/network_io.py",
    "src/ghsci/storage/duckdb/osm_network.py",
    "src/ghsci/storage/interfaces/osm_network.py",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _implementation_sha256() -> str:
    """Bind certification evidence to every relevant implementation byte."""

    digest = hashlib.sha256()
    for relative in IMPLEMENTATION_PATHS:
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(bytes.fromhex(_sha256_file(ROOT / relative)))
    return digest.hexdigest()


def _git_revision() -> str | None:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607 - the checkout's git
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip() or None


def _region(path: Path) -> Any:
    payload = json.loads(path.read_text())
    if isinstance(payload, list):
        if not payload or "geojson" not in payload[0]:
            raise ValueError(f"Nominatim response {path} has no polygon result")
        return shape(payload[0]["geojson"])
    if payload.get("type") == "FeatureCollection":
        import shapely

        return shapely.union_all(
            [shape(feature["geometry"]) for feature in payload["features"]]
        )
    if payload.get("type") == "Feature":
        return shape(payload["geometry"])
    return shape(payload)


def _max_rss_bytes() -> int:
    peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return peak if sys.platform == "darwin" else peak * 1024


def _artifact_hashes(root: Path) -> dict[str, str]:
    return {
        name: _sha256_file(root / name) for name in ("nodes.parquet", "edges.parquet")
    }


def _worker(args: argparse.Namespace) -> int:
    import geopandas as gpd

    from ghsci.loaders.builtins.network import NetworkLoader, NetworkLoaderParams
    from ghsci.loaders.builtins.osm_network_extract import PbfMetadata
    from ghsci.spatial.columnar_network import semantic_network_tables_sha256
    from ghsci.spatial.network_io import (
        write_network_parquet,
        write_network_tables_parquet,
    )

    region = _region(args.region)
    output = args.output_dir
    output.mkdir(parents=True, exist_ok=False)
    params = NetworkLoaderParams(
        feature_type_id="00000000-0000-0000-0000-000000000001",
        profile=args.profile,
        target_crs=args.target_crs,
        apply_osmnx_simplify=True,
        retain_all=False,
        builder_backend=args.backend,
    )
    loader = NetworkLoader()
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="ghsci-network-cert-worker-") as work:
        if args.backend == "legacy_osmnx_xml":
            from ghsci.loaders.builtins.network import _guard_polygon

            min_x, min_y, max_x, max_y = _guard_polygon(region).bounds
            required_bounds = (
                float(min_x),
                float(min_y),
                float(max_x),
                float(max_y),
            )
            graph, extraction = loader._build_graph(  # noqa: SLF001
                pbf_path=args.pbf,
                region_polygon=region,
                params=params,
                target_crs=args.target_crs,
                work_dir=Path(work),
                required_bounds=required_bounds,
                source_metadata=PbfMetadata(
                    bounds=required_bounds, replication_timestamp=None
                ),
            )
            write_network_parquet(
                graph, output / "nodes.parquet", output / "edges.parquet"
            )
            stage_seconds: dict[str, float] = {}
            spill_bytes = 0
            extraction_stats = extraction.to_dict()
        else:
            from ghsci.loaders.builtins.network import _guard_polygon

            result = loader._build_columnar(  # noqa: SLF001
                pbf_path=args.pbf,
                region_polygon=region,
                guarded_polygon=_guard_polygon(region),
                params=params,
                target_crs=args.target_crs,
                work_dir=Path(work),
            )
            write_network_tables_parquet(
                result.nodes,
                result.edges,
                output / "nodes.parquet",
                output / "edges.parquet",
            )
            stage_seconds = result.stage_seconds
            spill_bytes = result.read_stats.spill_bytes
            extraction_stats = {
                key: value
                for key, value in asdict(result.read_stats).items()
                if key != "spill_bytes"
            }

    nodes = gpd.read_parquet(output / "nodes.parquet")
    edges = gpd.read_parquet(output / "edges.parquet")
    summary = {
        "backend": args.backend,
        "implementation_sha256": _implementation_sha256(),
        "wall_seconds": time.perf_counter() - started,
        "peak_rss_bytes": _max_rss_bytes(),
        "spill_bytes": spill_bytes,
        "nodes": len(nodes),
        "edges": len(edges),
        "semantic_network_sha256": semantic_network_tables_sha256(nodes, edges),
        "artifact_sha256": _artifact_hashes(output),
        "stage_seconds": stage_seconds,
        "extraction": extraction_stats,
    }
    args.result.write_text(json.dumps(summary, indent=2))
    return 0


def _percentile(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * quantile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _run_worker(
    *,
    fixture: dict[str, Any],
    backend: str,
    run_number: int,
    results_dir: Path,
    reuse_result: bool,
) -> dict[str, Any]:
    run_root = results_dir / fixture["id"] / backend / f"run-{run_number:02d}"
    result_path = run_root.parent / f"run-{run_number:02d}.json"
    if reuse_result and result_path.is_file():
        reusable_payload: object = json.loads(result_path.read_text())
        if not isinstance(reusable_payload, dict):
            raise RuntimeError(f"Reusable result is not an object: {result_path}")
        result = cast(dict[str, Any], reusable_payload)
        if result.get("backend") != backend:
            raise RuntimeError(f"Reusable result has wrong backend: {result_path}")
        if result.get("implementation_sha256") != _implementation_sha256():
            raise RuntimeError(
                f"Reusable result has stale implementation fingerprint: {result_path}"
            )
        if _artifact_hashes(run_root) != result.get("artifact_sha256"):
            raise RuntimeError(f"Reusable artifact checksum mismatch: {run_root}")
        return result
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "--backend",
        backend,
        "--pbf",
        str(fixture["pbf"]),
        "--region",
        str(fixture["region"]),
        "--target-crs",
        fixture["target_crs"],
        "--profile",
        fixture.get("profile", "ghsci_pedestrian"),
        "--output-dir",
        str(run_root),
        "--result",
        str(result_path),
    ]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    started = time.perf_counter()
    process = subprocess.Popen(command, env=env)
    monitored = psutil.Process(process.pid)
    monitored_peak = 0
    while process.poll() is None:
        try:
            monitored_peak = max(monitored_peak, monitored.memory_info().rss)
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            pass
        time.sleep(0.02)
    if process.returncode != 0:
        raise RuntimeError(
            f"{fixture['id']} {backend} run {run_number} failed with "
            f"exit code {process.returncode}"
        )
    payload: object = json.loads(result_path.read_text())
    if not isinstance(payload, dict):
        raise RuntimeError(f"Worker result is not an object: {result_path}")
    result = cast(dict[str, Any], payload)
    result["orchestrator_wall_seconds"] = time.perf_counter() - started
    result["monitored_peak_rss_bytes"] = monitored_peak
    result["peak_rss_bytes"] = max(result["peak_rss_bytes"], monitored_peak)
    return result


def _certify_fixture(
    fixture: dict[str, Any],
    *,
    legacy_runs: int,
    columnar_runs: int,
    root: Path,
    reuse_results: bool,
) -> dict[str, Any]:
    runs: dict[str, list[dict[str, Any]]] = {backend: [] for backend in BACKENDS}
    for backend, repetitions in (
        ("legacy_osmnx_xml", legacy_runs),
        ("columnar_v1", columnar_runs),
    ):
        for run_number in range(1, repetitions + 1):
            print(f"{fixture['id']}: {backend} {run_number}/{repetitions}", flush=True)
            runs[backend].append(
                _run_worker(
                    fixture=fixture,
                    backend=backend,
                    run_number=run_number,
                    results_dir=root,
                    reuse_result=reuse_results,
                )
            )

    legacy = runs["legacy_osmnx_xml"]
    columnar = runs["columnar_v1"]
    oracle_hashes = {run["semantic_network_sha256"] for run in legacy}
    candidate_hashes = {run["semantic_network_sha256"] for run in columnar}
    candidate_node_hashes = {
        run["artifact_sha256"]["nodes.parquet"] for run in columnar
    }
    candidate_edge_hashes = {
        run["artifact_sha256"]["edges.parquet"] for run in columnar
    }
    legacy_p95 = _percentile([run["wall_seconds"] for run in legacy], 0.95)
    columnar_p95 = _percentile([run["wall_seconds"] for run in columnar], 0.95)
    speedup = legacy_p95 / columnar_p95
    max_rss_bytes = max(run["peak_rss_bytes"] for run in columnar)
    max_spill_bytes = max(run["spill_bytes"] for run in columnar)
    issues: list[str] = []
    if len(oracle_hashes) != 1 or candidate_hashes != oracle_hashes:
        issues.append("scientific_content_mismatch")
    if len(candidate_node_hashes) != 1 or len(candidate_edge_hashes) != 1:
        issues.append("columnar_artifact_nondeterministic")
    if speedup < float(fixture.get("minimum_p95_speedup", 2.0)):
        issues.append("p95_speedup_below_gate")
    if max_rss_bytes > int(fixture["max_peak_rss_bytes"]):
        issues.append("peak_rss_above_gate")
    if max_spill_bytes > int(fixture["max_spill_bytes"]):
        issues.append("spill_above_gate")
    return {
        "id": fixture["id"],
        "classifications": fixture["classifications"],
        "pbf_sha256": fixture["pbf_sha256"],
        "region_sha256": fixture["region_sha256"],
        "pbf_bytes": Path(fixture["pbf"]).stat().st_size,
        "target_crs": fixture["target_crs"],
        "profile": fixture.get("profile", "ghsci_pedestrian"),
        "legacy": {
            "runs": legacy_runs,
            "wall_seconds": [run["wall_seconds"] for run in legacy],
            "p95_wall_seconds": legacy_p95,
            "worst_peak_rss_bytes": max(run["peak_rss_bytes"] for run in legacy),
        },
        "columnar": {
            "runs": columnar_runs,
            "wall_seconds": [run["wall_seconds"] for run in columnar],
            "p95_wall_seconds": columnar_p95,
            "worst_peak_rss_bytes": max_rss_bytes,
            "worst_spill_bytes": max_spill_bytes,
            "artifact_sha256": {
                "nodes.parquet": next(iter(candidate_node_hashes)),
                "edges.parquet": next(iter(candidate_edge_hashes)),
            },
        },
        "nodes": columnar[0]["nodes"],
        "edges": columnar[0]["edges"],
        "semantic_network_sha256": columnar[0]["semantic_network_sha256"],
        "p95_speedup": speedup,
        "issues": issues,
        "gate_pass": not issues,
    }


def _orchestrate(args: argparse.Namespace) -> int:
    if args.legacy_runs < 3 or args.columnar_runs < 5:  # noqa: PLR2004
        raise SystemExit("certification requires >=3 legacy and >=5 columnar runs")
    matrix = json.loads(args.matrix.read_text())
    if matrix.get("schema_version") != 1:
        raise SystemExit("unsupported matrix schema_version")
    fixtures = matrix.get("fixtures") or []
    for fixture in fixtures:
        fixture["pbf"] = str((args.matrix.parent / fixture["pbf"]).resolve())
        fixture["region"] = str((args.matrix.parent / fixture["region"]).resolve())
        actual_sha = _sha256_file(Path(fixture["pbf"]))
        if actual_sha != fixture["pbf_sha256"]:
            raise SystemExit(
                f"{fixture['id']}: PBF SHA mismatch: {actual_sha} != "
                f"{fixture['pbf_sha256']}"
            )
        actual_region_sha = _sha256_file(Path(fixture["region"]))
        if actual_region_sha != fixture["region_sha256"]:
            raise SystemExit(
                f"{fixture['id']}: region SHA mismatch: {actual_region_sha} != "
                f"{fixture['region_sha256']}"
            )
    args.results_dir.mkdir(parents=True, exist_ok=args.reuse_results)
    certified = [
        _certify_fixture(
            fixture,
            legacy_runs=args.legacy_runs,
            columnar_runs=args.columnar_runs,
            root=args.results_dir,
            reuse_results=args.reuse_results,
        )
        for fixture in fixtures
    ]
    observed_classes = {
        classification
        for fixture in certified
        for classification in fixture["classifications"]
    }
    required_classes = set(matrix.get("required_classifications") or [])
    missing_classes = sorted(required_classes - observed_classes)
    observed_profiles = {fixture["profile"] for fixture in certified}
    required_profiles = set(matrix.get("required_profiles") or [])
    missing_profiles = sorted(required_profiles - observed_profiles)
    report = {
        "schema_version": 1,
        "matrix_sha256": _sha256_file(args.matrix),
        "implementation_sha256": _implementation_sha256(),
        "git_revision": _git_revision(),
        "runtime": {
            "python": platform.python_version(),
            "osmnx": version("osmnx"),
            "duckdb": version("duckdb"),
            "pyrosm": version("pyrosm"),
            "platform": platform.platform(),
        },
        "fresh_process_policy": {
            "legacy_runs": args.legacy_runs,
            "columnar_runs": args.columnar_runs,
            "os_page_cache": "uncontrolled",
        },
        "fixtures": certified,
        "required_classifications": sorted(required_classes),
        "missing_classifications": missing_classes,
        "required_profiles": sorted(required_profiles),
        "missing_profiles": missing_profiles,
        "city_gates_pass": all(fixture["gate_pass"] for fixture in certified),
        "matrix_complete": not missing_classes and not missing_profiles,
    }
    report["default_cutover_authorized"] = (
        report["city_gates_pass"] and report["matrix_complete"]
    )
    encoded = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    report["evidence_sha256"] = hashlib.sha256(encoded).hexdigest()
    report_path = args.results_dir / "certification-report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if report["default_cutover_authorized"] else 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--backend", choices=BACKENDS)
    parser.add_argument("--pbf", type=Path)
    parser.add_argument("--region", type=Path)
    parser.add_argument("--target-crs")
    parser.add_argument("--profile", default="ghsci_pedestrian")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--result", type=Path)
    parser.add_argument("--matrix", type=Path)
    parser.add_argument("--results-dir", type=Path)
    parser.add_argument("--legacy-runs", type=int, default=3)
    parser.add_argument("--columnar-runs", type=int, default=5)
    parser.add_argument("--reuse-results", action="store_true")
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.worker:
        required = (
            args.backend,
            args.pbf,
            args.region,
            args.target_crs,
            args.output_dir,
            args.result,
        )
        if any(value is None for value in required):
            raise SystemExit("worker mode is missing required arguments")
        return _worker(args)
    if args.matrix is None or args.results_dir is None:
        raise SystemExit("orchestrator mode requires --matrix and --results-dir")
    return _orchestrate(args)


if __name__ == "__main__":
    raise SystemExit(main())
