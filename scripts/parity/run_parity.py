#!/usr/bin/env python
"""Fresh Las Palmas legacy↔v2 parity computes (scratch; data_parity/ is gitignored).

Two coherent in-process runs from HEAD, driven through the *current* API core
(resolve_apply_args → Orchestrator.run), writing to a fresh workspace so the
surviving reports/DuckDBs stay intact:

  primary  — the shipped `las_palmas_example_config()` AS-IS (raster_pixels grid,
             which is cell-coincident with legacy). Full apply + full indicator sweep.
  variant  — the same config with the population source switched to the
             `metric_regular` grid. Full apply (OSM/network cache-reused from the
             primary run) + only the grid-dependent indicators (no ~13-min Dijkstra).

Run:  .venv/bin/python data_parity/run_parity.py            # both
      .venv/bin/python data_parity/run_parity.py primary    # just primary
      .venv/bin/python data_parity/run_parity.py variant    # just variant
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

from ghsci.code_version import code_version
from ghsci.indicators import indicator_registry
from ghsci.orchestration import Orchestrator, resolve_apply_args
from ghsci.orchestration.resolver import resolve_indicator_run_args
from ghsci.settings import DeploymentConfig
from ghsci.settings.examples import las_palmas_example_config
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ProjectId

WORKSPACE = Path(os.environ.get("PARITY_WORKSPACE", "data_parity/rerun"))
SUMMARY = WORKSPACE / "run_summary.json"

# Grid-dependent slugs for the metric_regular variant — everything that reads the
# population grid. The full Dijkstra distance/access producers are deliberately
# excluded (they don't depend on grid_method and dominate wall-clock).
GRID_DEPENDENT = {
    "population_per_sqkm",
    "pop_per_sqkm",
    "sp_local_nh_avg_pop_density",
    "local_nh_population_density",
    "pop_nh_pop_density",
}


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _build_backend() -> tuple[DuckdbBackend, DeploymentConfig]:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(WORKSPACE),
                # dev: bundled example files are trusted via the sandbox allowlist,
                # but disabling the gate keeps the script dependency-free.
                "allow_unrestricted_uploads": True,
            },
            # in-process (we call orch.run() directly) + no orphan reconciliation.
            "executor": {
                "apply_in_subprocess": False,
                "reconcile_orphaned_at_startup": False,
            },
        }
    )
    return DuckdbBackend(deployment), deployment


def _variant_config(codename: str):
    """The shipped example with population switched to the metric_regular grid.

    Grid-processing knobs live in the typed ``project_config.population`` section —
    the resolver strips them from ``sources.population.params`` (source identity only),
    so they MUST be set here (source_canonicalization.py:278-287).
    """
    from ghsci.settings.population import PopulationConfig

    base = las_palmas_example_config(codename=codename)
    return base.model_copy(
        update={
            "population": PopulationConfig(
                grid_method="metric_regular",
                grid_size_m=100.0,
                grid_crs="EPSG:5635",
            )
        }
    )


def _apply(backend, deployment, config, project_id):
    data_dir = deployment.storage.data_dir
    backend.project_config.save_intent(project_id, config)
    snap = backend.project_config.create_snapshot(
        project_id, config, source="cli", code_version=code_version()
    )
    pb = backend.open_project_backend(project_id)
    pb.indicator_catalog.sync(indicator_registry.to_manifest())
    args = resolve_apply_args(
        config,
        pb,
        population_cache_dir=deployment.cache.dir_for("population"),
        gtfs_cache_dir=deployment.cache.dir_for("gtfs"),
        transitland_api_key=None,
    )
    orch = Orchestrator(
        global_backend=backend,
        project_backend=pb,
        project_id=project_id,
        config_snapshot_id=snap.id,
        scratch_dir=data_dir / "scratch",
        artifact_dir=data_dir / "artifacts" / str(project_id),
        cache_dir=deployment.cache.dir,
        code_version=code_version(),
        loader_classes=args.loader_classes,
        indicator_slugs=[],  # ingest-only
        sources=args.sources,
        params_by_role=args.params_by_role,
        network_mode=args.network_mode,
        created_by="parity-script",
    )
    final = orch.run()
    return snap, final, pb


def _indicators(backend, deployment, config, project_id, pb, snap, *, only=None):
    data_dir = deployment.storage.data_dir
    ind = resolve_indicator_run_args(config, pb)
    slugs = list(ind.indicator_slugs)
    if only is not None:
        slugs = [s for s in slugs if s in only]
    params_by_slug = {k: v for k, v in ind.params_by_slug.items() if k in slugs}
    orch = Orchestrator(
        global_backend=backend,
        project_backend=pb,
        project_id=project_id,
        config_snapshot_id=snap.id,
        scratch_dir=data_dir / "scratch",
        cache_dir=deployment.cache.dir,
        code_version=code_version(),
        loader_classes=[],
        indicator_slugs=slugs,
        sources={},
        params_by_role={},
        params_by_slug=params_by_slug,
        network_mode=ind.network_mode,
        created_by="parity-script",
    )
    final = orch.run()
    return final, slugs


def _run_one(backend, deployment, *, label, config, only_indicators=None):
    project_id = ProjectId(uuid4())
    _log(f"[{label}] apply (project {project_id}) …")
    t0 = time.time()
    snap, apply_run, pb = _apply(backend, deployment, config, project_id)
    _log(
        f"[{label}] apply {apply_run.status} in {time.time() - t0:.0f}s "
        f"(reason={getattr(apply_run, 'status_reason', None)!r})"
    )
    ind_status, slugs = None, []
    if apply_run.status in ("succeeded", "partial_success"):
        _log(f"[{label}] indicators …")
        t1 = time.time()
        ind_run, slugs = _indicators(
            backend, deployment, config, project_id, pb, snap, only=only_indicators
        )
        ind_status = ind_run.status
        _log(
            f"[{label}] indicators {ind_status} in {time.time() - t1:.0f}s "
            f"({len(slugs)} slugs)"
        )
    return {
        "label": label,
        "codename": config.codename,
        "project_id": str(project_id),
        "project_db": str(
            deployment.storage.project_db_dir / str(project_id) / "project.duckdb"
        ),
        "apply_status": apply_run.status,
        "indicator_status": ind_status,
        "indicator_slugs": slugs,
    }


def main() -> int:
    which = sys.argv[1] if len(sys.argv) > 1 else "both"
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    backend, deployment = _build_backend()
    plan = []
    if which in ("both", "primary"):
        plan.append(
            ("primary_raster_pixels", las_palmas_example_config(codename="lp-parity-rp"), None)
        )
    if which in ("both", "variant"):
        plan.append(
            ("variant_metric_regular", _variant_config("lp-parity-mr"), GRID_DEPENDENT)
        )
    results = []
    try:
        for label, config, only in plan:
            try:
                results.append(
                    _run_one(
                        backend, deployment, label=label, config=config, only_indicators=only
                    )
                )
            except Exception as exc:  # keep going so one failure doesn't sink the other
                import traceback

                _log(f"[{label}] ERROR: {exc!r}")
                traceback.print_exc()
                results.append({"label": label, "apply_status": "error", "error": repr(exc)})
    finally:
        backend.close()
    SUMMARY.write_text(json.dumps(results, indent=2))
    _log(f"summary → {SUMMARY}")
    print(json.dumps(results, indent=2), flush=True)
    ok = all(
        r["apply_status"] in ("succeeded", "partial_success") for r in results
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
