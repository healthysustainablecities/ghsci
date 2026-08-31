#!/usr/bin/env python
"""Re-derive the Las Palmas network at region.buffer_m=5000 (scratch; data_parity/ is gitignored).

Diagnostic only — does NOT touch the shipped example. Runs the real
region -> osm -> network loader chain from HEAD through the current API core
(resolve_apply_args -> Orchestrator.run), with the example config's buffer
widened from 1600 m to 5000 m so the graph is built on the same extent as the
legacy 5000 m run in data_parity/las_palmas_2023/.

Ingest-only, and only the three loaders the network needs — no sample points,
POI, open space, GTFS or indicators (none of them are under test here).

Run:  .venv/bin/python data_parity/rederive_buf5000.py
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from uuid import uuid4

from ghsci.code_version import code_version
from ghsci.indicators import indicator_registry
from ghsci.loaders.builtins import OsmLoader, RegionLoader
from ghsci.loaders.builtins.network import NetworkLoader
from ghsci.orchestration import Orchestrator, resolve_apply_args
from ghsci.settings import DeploymentConfig
from ghsci.settings.examples import las_palmas_example_config
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ProjectId

WORKSPACE = Path("data_parity/buf5000")
OUT = WORKSPACE / "run_summary.json"
BUFFER_M = 5000.0


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main() -> int:
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(WORKSPACE),
                "allow_unrestricted_uploads": True,
            },
            "executor": {
                "apply_in_subprocess": False,
                "reconcile_orphaned_at_startup": False,
            },
        }
    )
    backend = DuckdbBackend(deployment)

    base = las_palmas_example_config(codename="lp-buf5000")
    config = base.model_copy(
        update={"region": base.region.model_copy(update={"buffer_m": BUFFER_M})}
    )
    assert config.region.buffer_m == BUFFER_M
    _log(f"region.buffer_m = {config.region.buffer_m} (example ships {base.region.buffer_m})")

    project_id = ProjectId(uuid4())
    data_dir = deployment.storage.data_dir
    try:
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
        # Network chain only. topological_order takes the closure over required
        # upstream_loaders, so these three resolve to region -> osm -> network.
        chain = [RegionLoader, OsmLoader, NetworkLoader]
        _log(f"apply (project {project_id}) — {[c.__name__ for c in chain]} …")
        t0 = time.time()
        orch = Orchestrator(
            global_backend=backend,
            project_backend=pb,
            project_id=project_id,
            config_snapshot_id=snap.id,
            scratch_dir=data_dir / "scratch",
            artifact_dir=data_dir / "artifacts" / str(project_id),
            cache_dir=deployment.cache.dir,
            code_version=code_version(),
            loader_classes=chain,
            indicator_slugs=[],
            sources=args.sources,
            params_by_role=args.params_by_role,
            network_mode=args.network_mode,
            created_by="buf5000-rederive",
        )
        final = orch.run()
        _log(
            f"apply {final.status} in {time.time() - t0:.0f}s "
            f"(reason={getattr(final, 'status_reason', None)!r})"
        )
        graph_dir = next(
            (data_dir / "artifacts" / str(project_id) / "network").rglob("meta.json")
        ).parent
        _log(f"graph artifact: {graph_dir}")
        OUT.write_text(
            json.dumps(
                {
                    "project_id": str(project_id),
                    "buffer_m": BUFFER_M,
                    "apply_status": final.status,
                    "graph_dir": str(graph_dir),
                    "meta": json.loads((graph_dir / "meta.json").read_text()),
                },
                indent=2,
            )
        )
        _log(f"wrote {OUT}")
    finally:
        backend.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
