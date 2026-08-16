# ruff: noqa: T201, E501
"""Profile the neighbourhood-density memo against the REAL Turin project.

Step 0 of the indicator-performance plan: find where the density time actually
goes before anything under ``src/`` changes. Synthetic component benchmarks
accounted for only ~14 s of a reported ~45 s, so the split has to come from the
real database, the real pedestrian graph and the real reach distribution.

Nothing here is production code. It copies the project database, wipes the
density result sets *in the copy* so the worker recomputes instead of hitting
the duplicate guard, and re-runs the real kernel through the real worker with
``tests.perf.phase_split``'s recorder patched over the call sites.

The stored published values are read BEFORE the wipe and used as the parity
oracle: if the recomputation does not reproduce them exactly, this bench is not
measuring production and every number it prints is void.

Usage::

    ./venv/bin/python -m bench.bench_density
    ./venv/bin/python -m bench.bench_density --project <uuid> --slug <slug>
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import statistics
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psutil

from ghsci.indicators import indicator_registry
from ghsci.indicators.worker import IndicatorWorker
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb.backend import DuckdbProjectBackend
from ghsci.storage.duckdb.connection import open_connection
from ghsci.storage.duckdb.migrations import MigrationRunner
from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, TaskId
from tests.perf.phase_split import _DEFAULT_PROBES, _Recorder

_PROJECT_MIGRATIONS = (
    Path(__file__).resolve().parents[1] / "src/ghsci/migrations/v1/project"
)
TURIN = "ce44c8ee-5cdb-4438-864b-06b1ea15865d"
DENSITY_SLUGS = (
    "sp_local_nh_avg_pop_density",
    "sp_local_nh_avg_intersection_density",
)

# The density path's own internals, which the shared probe set does not cover.
_EXTRA_PROBES: tuple[tuple[str, str], ...] = (
    (
        "  intersection points",
        "ghsci.indicators.builtins.accessibility:_intersection_points",
    ),
    (
        "  density per sample (memo)",
        "ghsci.indicators.builtins.accessibility:_density_per_sample",
    ),
    (
        "  sample point load",
        "ghsci.indicators.builtins.accessibility:_load_sample_points",
    ),
    (
        "  relational reduce",
        "ghsci.indicators.builtins.accessibility:_densities_for_nodes",
    ),
    (
        "    scratch SQL",
        "ghsci.storage.duckdb.scratch:DuckdbAnalyticalScratch.arrow",
    ),
    (
        "    scratch bind",
        "ghsci.storage.duckdb.scratch:DuckdbAnalyticalScratch.register",
    ),
)


def _deployment_for(db_path: Path) -> DeploymentConfig:
    root = db_path.parent / ".bench-runtime"
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(root),
                "global_db_path": str(root / "global.duckdb"),
                "project_db_dir": str(root / "projects"),
            }
        }
    )


def _open(db_path: Path, project_id: ProjectId) -> tuple[Any, Any]:
    """Open the copy, migrating it to head first.

    The real Turin database predates migration 0012 (``input_generation``), which
    Phase 1 added, so the reuse-key path would fault without this. Migrating the
    *copy* is also what production would do on next open."""
    raw = open_connection(db_path, deployment=_deployment_for(db_path))
    MigrationRunner(raw, load_spatial=False).apply_directory(_PROJECT_MIGRATIONS)
    con = ThreadSafeConnection(raw)
    return con, DuckdbProjectBackend(project_id, con)


def _published(con: Any, slug: str) -> dict[str, float]:
    """The newest succeeded result set's values — the parity oracle."""
    rows = con.execute(
        "SELECT r.feature_id, r.value_numeric FROM curated.indicator_result r "
        "WHERE r.result_set_id = ("
        "  SELECT id FROM curated.indicator_result_set "
        "  WHERE indicator_slug = ? AND status = 'succeeded' "
        "  ORDER BY completed_at DESC LIMIT 1)",
        [slug],
    ).fetchall()
    return {str(fid): float(v) for fid, v in rows if v is not None}


def _run_params(con: Any, slug: str) -> tuple[dict[str, Any], str | None]:
    row = con.execute(
        "SELECT parameters_json, network_mode FROM curated.indicator_result_set "
        "WHERE indicator_slug = ? AND status = 'succeeded' "
        "ORDER BY completed_at DESC LIMIT 1",
        [slug],
    ).fetchone()
    if row is None:
        return {}, None
    params = json.loads(row[0]) if isinstance(row[0], str) else (row[0] or {})
    return dict(params), row[1]


class _PeakRss(threading.Thread):
    """Sample this process's RSS at 5 ms while the kernel runs."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self._stop = threading.Event()
        self.peak = 0
        self.samples = 0
        self._p = psutil.Process()

    def run(self) -> None:
        while not self._stop.is_set():
            self.peak = max(self.peak, int(self._p.memory_info().rss))
            self.samples += 1
            self._stop.wait(0.005)

    def stop(self) -> None:
        self._stop.set()
        self.join(timeout=2)


def _install_distribution_capture(sink: dict[str, Any]) -> list[tuple[Any, str, Any]]:
    """Capture the real reach / node-cell distributions the synthetic proxies
    guessed at, from the pair-block iterator the density path actually uses."""
    import numpy as np

    import ghsci.indicators.builtins.accessibility as acc

    undo: list[tuple[Any, str, Any]] = []
    original_blocks = acc.iter_reachable_pair_blocks

    def blocks(*args: Any, **kwargs: Any) -> Any:
        sizes: list[int] = []
        total = 0
        for src, dst in original_blocks(*args, **kwargs):
            counts = np.unique(src, return_counts=True)[1]
            sizes.extend(int(c) for c in counts)
            total += int(src.size)
            yield src, dst
        sink["reach_sizes"] = sizes
        sink["pairs"] = total

    acc.iter_reachable_pair_blocks = blocks
    undo.append((acc, "iter_reachable_pair_blocks", original_blocks))

    original_attrs = acc._build_density_node_attrs

    def attrs(*args: Any, **kwargs: Any) -> Any:
        out = original_attrs(*args, **kwargs)
        sink["node_to_cells"] = out[0]
        return out

    acc._build_density_node_attrs = attrs
    undo.append((acc, "_build_density_node_attrs", original_attrs))
    return undo


def _classify_parity(
    oracle: dict[str, float], fresh: dict[str, float], *, rtol: float
) -> tuple[str, dict[str, Any]]:
    """Separate last-place arithmetic from a genuinely changed answer.

    Demanding bit-equality against values a *different commit* produced is
    brittle: a scipy/numpy/GEOS bump can move a result by an ulp with no logic
    change. But loosening blindly is also wrong, so the two regimes are measured
    rather than assumed, and on this kernel they are ~13 orders of magnitude
    apart:

    - arithmetic drift (e.g. swapping ``math.fsum`` for ``np.add.reduce``)
      measured **1.09e-11**, which is 1-6 ulps at these magnitudes;
    - one grid cell flipping in or out of a node's reachable set — the real
      fragility, since ``distance <= buffer`` is a threshold — moves the mean by
      **22 to 159**, i.e. ~1e13 ulps.

    Any rtol between them separates the two cleanly; the default matches the
    repo's existing certification tolerance. A tolerance cannot mask a
    membership flip, which is exactly why one is safe here.
    """
    shared = [k for k in oracle if k in fresh]
    deltas = [(abs(fresh[k] - oracle[k]), oracle[k]) for k in shared]
    differing = [(d, o) for d, o in deltas if d != 0.0]
    if not differing:
        return "EXACT", {
            "differing": 0,
            "max_abs": 0.0,
            "max_rel": 0.0,
            "max_ulps": 0.0,
        }
    max_abs = max(d for d, _ in differing)
    max_rel = max(d / abs(o) for d, o in differing if o)
    max_ulps = max(d / math.ulp(abs(o)) for d, o in differing if o)
    verdict = "ARITHMETIC" if max_rel <= rtol else "DIVERGENT"
    return verdict, {
        "differing": len(differing),
        "max_abs": max_abs,
        "max_rel": max_rel,
        "max_ulps": max_ulps,
    }


def _describe(name: str, values: list[int]) -> str:
    if not values:
        return f"  {name:24} (none captured)"
    q = statistics.quantiles(values, n=100) if len(values) > 1 else [values[0]] * 99
    return (
        f"  {name:24} n={len(values):>8,}  mean={statistics.mean(values):8.1f}  "
        f"p50={q[49]:8.1f}  p95={q[94]:8.1f}  max={max(values):8,}"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", default=TURIN)
    ap.add_argument("--slug", default=DENSITY_SLUGS[0])
    ap.add_argument("--data-dir", default="data/projects")
    ap.add_argument("--json", dest="json_path", default=None)
    ap.add_argument(
        "--rtol",
        type=float,
        default=1e-12,
        help=(
            "relative tolerance separating last-place arithmetic from a changed "
            "answer; matches the repo's certification tolerance (default %(default)s)"
        ),
    )
    ap.add_argument(
        "--no-scratch",
        action="store_true",
        help=(
            "force the in-process row reduction (the fallback every direct kernel "
            "call takes) instead of the relational one, to prove they agree at "
            "city scale rather than only on the unit fixture"
        ),
    )
    args = ap.parse_args(argv)

    source_db = Path(args.data_dir) / args.project / "project.duckdb"
    if not source_db.exists():
        print(f"no project database at {source_db}")
        return 2

    project_id = ProjectId(UUID(args.project))
    with tempfile.TemporaryDirectory(prefix="ghsci-bench-density-") as tmp:
        work = Path(tmp) / "project.duckdb"
        print(f"copying {source_db} ({source_db.stat().st_size / 1e6:.0f} MB) ...")
        shutil.copy2(source_db, work)

        con, pb = _open(work, project_id)
        try:
            oracle = _published(con, args.slug)
            params, network_mode = _run_params(con, args.slug)
            print(
                f"oracle: {len(oracle):,} published values for {args.slug!r}; "
                f"network_mode={network_mode!r} params={params}"
            )
            if not oracle:
                print("no published values to compare against — aborting")
                return 2

            # Force a real recompute in the COPY: the duplicate guard would
            # otherwise hand back the stored result set without running a kernel.
            con.execute(
                "DELETE FROM curated.indicator_result WHERE result_set_id IN "
                "(SELECT id FROM curated.indicator_result_set WHERE indicator_slug = ?)",
                [args.slug],
            )
            con.execute(
                "DELETE FROM curated.indicator_result_set WHERE indicator_slug = ?",
                [args.slug],
            )

            recorder = _Recorder()
            for label, target in (*_DEFAULT_PROBES, *_EXTRA_PROBES):
                if (err := recorder.install(label, target)) is not None:
                    print(f"  warning: skipped probe {err}")
            recorder.install_kernel_probe(indicator_registry, args.slug)
            sink: dict[str, Any] = {}
            undo = _install_distribution_capture(sink)
            if args.no_scratch:
                import ghsci.indicators.builtins.accessibility as _acc

                # Force scratch=None so the memo takes the batched row
                # reduction. Stubbing _densities_for_nodes instead would drop to
                # per-node single-source searches, which is a third path and not
                # the fallback we want to certify.
                original_compute = _acc._compute_density_per_sample

                def _row_only(*a: Any, **k: Any) -> Any:
                    k["scratch"] = None
                    return original_compute(*a, **k)

                _acc._compute_density_per_sample = _row_only
                undo.append((_acc, "_compute_density_per_sample", original_compute))

            worker = IndicatorWorker(
                project_backend=pb,
                project_id=project_id,
                config_snapshot_id=ConfigSnapshotId(uuid4()),
                registry=indicator_registry,
                scratch_dir=Path(tmp) / "scratch",
            )
            rss = _PeakRss()
            rss.start()
            started = time.perf_counter()
            try:
                rs = worker.run_indicator(
                    args.slug,
                    task_id=TaskId(uuid4()),
                    network_mode=network_mode,
                    parameters_json=params,
                )
                total_s = time.perf_counter() - started
            finally:
                rss.stop()
                recorder.uninstall()
                for owner, attr, original in reversed(undo):
                    setattr(owner, attr, original)

            fresh = {
                str(fid): float(v)
                for fid, v in con.execute(
                    "SELECT feature_id, value_numeric FROM curated.indicator_result "
                    "WHERE result_set_id = ?",
                    [str(rs.id)],
                ).fetchall()
                if v is not None
            }

            # ---- parity FIRST: a failed oracle voids every timing below ----
            missing = set(oracle) - set(fresh)
            extra = set(fresh) - set(oracle)
            verdict, stats = _classify_parity(oracle, fresh, rtol=args.rtol)
            parity_ok = not missing and not extra and verdict != "DIVERGENT"
            print(f"\n=== PARITY vs published ({args.slug}) ===")
            print(f"  published rows : {len(oracle):,}")
            print(f"  recomputed rows: {len(fresh):,}")
            print(f"  missing        : {len(missing):,}")
            print(f"  unexpected     : {len(extra):,}")
            print(f"  rows differing : {stats['differing']:,}")
            print(f"  max_abs_diff   : {stats['max_abs']!r}")
            print(f"  max_rel_diff   : {stats['max_rel']:.3e}")
            print(f"  max diff, ulps : {stats['max_ulps']:.3e}")
            print(f"  VERDICT        : {verdict}{'' if parity_ok else '  <-- FAIL'}")
            if verdict == "ARITHMETIC":
                print(
                    "  (within rtol and only a few ulps wide: last-place arithmetic,\n"
                    "   not a changed answer. A membership flip is ~1e13 ulps.)"
                )

            measured = [p for p in recorder.phases.values() if p.calls]
            print(f"\n=== PHASE SPLIT ({total_s * 1000:.0f} ms total) ===")
            print(f"{'phase':32} {'excl ms':>10} {'incl ms':>10} {'%':>7} {'calls':>7}")
            print("-" * 72)
            for p in sorted(measured, key=lambda p: -p.exclusive_s):
                print(
                    f"{p.label:32} {p.exclusive_s * 1000:10.1f} "
                    f"{p.inclusive_s * 1000:10.1f} "
                    f"{p.exclusive_s / total_s * 100:6.1f}% {p.calls:7d}"
                )
            attributed = sum(p.exclusive_s for p in measured)
            print("-" * 72)
            print(
                f"{'unattributed':32} {(total_s - attributed) * 1000:10.1f} "
                f"{'':>10} {(total_s - attributed) / total_s * 100:6.1f}%"
            )

            print("\n=== MEMORY ===")
            print(
                f"  peak RSS {rss.peak / 1e9:.2f} GB over {rss.samples:,} samples @5 ms"
            )

            print("\n=== REAL DISTRIBUTIONS (synthetic proxies assumed reach=300) ===")
            reach_sizes = sink.get("reach_sizes") or []
            print(_describe("reachable nodes/source", reach_sizes))
            node_to_cells = sink.get("node_to_cells") or {}
            if node_to_cells:
                print(f"  node_to_cells entries    {len(node_to_cells):,}")
            if sink.get("pairs"):
                print(f"  total (source,node) pairs {sink['pairs']:,}")

            if args.json_path:
                out = Path(args.json_path)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(
                    json.dumps(
                        {
                            "project": args.project,
                            "slug": args.slug,
                            "total_ms": total_s * 1000,
                            "parity_ok": parity_ok,
                            "parity_verdict": verdict,
                            "parity_rtol": args.rtol,
                            "parity_stats": stats,
                            "peak_rss_bytes": rss.peak,
                            "phases": [
                                {
                                    "label": p.label,
                                    "exclusive_ms": p.exclusive_s * 1000,
                                    "inclusive_ms": p.inclusive_s * 1000,
                                    "calls": p.calls,
                                }
                                for p in sorted(measured, key=lambda p: -p.exclusive_s)
                            ],
                            "reach_pairs": sum(reach_sizes) if reach_sizes else None,
                        },
                        indent=2,
                    )
                )
                print(f"\nwrote {out}")
            return 0 if parity_ok else 1
        finally:
            pb.close()


if __name__ == "__main__":
    raise SystemExit(main())
