"""CLI: cProfile a single indicator end-to-end against a seeded backend.

Companion to ``tests/perf/test_indicator_benchmarks.py``. The benchmark
suite measures wall-clock; this CLI cracks open WHERE the wall-clock
goes (input fetch / fingerprint / kernel / persist) per indicator
via stdlib cProfile.

Usage::

    python3 -m tests.perf.profile_indicator \\
        --slug sp_daily_living_score \\
        --scale medium \\
        --output reports/profiles/

Writes ``<slug>.prof`` (binary, snakeviz-compatible) and prints the
top-30 cumulative-time frames. Run with ``--scale medium`` for
Las-Palmas-equivalent footprint (~5k grid_cells, ~30k sample_points).

Composite indicators have upstream dependencies that must be present
in the DB before the kernel can resolve its inputs. The CLI walks the
indicator catalog in topological order up to AND including the target
slug, running each prerequisite via ``IndicatorWorker.run_indicator``
*outside* the cProfile scope so only the target indicator's footprint
is measured.
"""

from __future__ import annotations

import argparse
import cProfile
import pstats
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from ghsci.indicators import indicator_registry
from ghsci.indicators._ephemeral import RunScopedEphemeralResults
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.worker import IndicatorWorker
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, TaskId
from ghsci.testing.synthetic import Scale
from tests._support.grid import seed_city_with_layers


def _topo_sort_to(target_slug: str) -> list[IndicatorSpec]:
    """Topologically sort the indicator catalog and return every spec
    from the start up to and including ``target_slug``. Raises if the
    slug is unknown or unreachable."""
    specs = list(indicator_registry.all_specs())
    by_slug = {s.slug: s for s in specs}
    if target_slug not in by_slug:
        raise SystemExit(
            f"unknown indicator slug: {target_slug!r}. available: {sorted(by_slug)}"
        )

    depends_on: dict[str, set[str]] = defaultdict(set)
    for spec in specs:
        for input_obj in spec.inputs.values():
            if isinstance(input_obj, IndicatorResultInput):
                depends_on[spec.slug].add(input_obj.dependency_indicator_slug)

    incoming = {s.slug: set(depends_on[s.slug]) for s in specs}
    ready = sorted([s for s, ups in incoming.items() if not ups])
    order: list[str] = []
    while ready:
        slug = ready.pop(0)
        order.append(slug)
        if slug == target_slug:
            break
        for downstream, ups in incoming.items():
            if slug in ups:
                ups.remove(slug)
                if not ups and downstream not in order:
                    ready.append(downstream)
        ready.sort()
    if target_slug not in order:
        raise SystemExit(
            f"target {target_slug!r} unreachable from catalog roots "
            "(cycle or missing dependency)"
        )
    return [by_slug[s] for s in order]


def _open_backend_seeded(
    scale: Scale, tmp_dir: Path
) -> tuple[Any, Any, ProjectId, ConfigSnapshotId]:
    """Build a fresh DuckDB project for this profile session."""
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_dir),
                "global_db_path": str(tmp_dir / "global.duckdb"),
                "project_db_dir": str(tmp_dir / "projects"),
            }
        }
    )
    backend = DuckdbBackend(deployment)
    project_id = ProjectId(uuid4())
    pb = backend.open_project_backend(project_id)
    pb.indicator_catalog.sync(indicator_registry.to_manifest())
    snapshot_id = ConfigSnapshotId(uuid4())
    seed_city_with_layers(pb, scale=scale, config_snapshot_id=snapshot_id)
    return backend, pb, project_id, snapshot_id


def _run_dependencies(
    deps: list[IndicatorSpec],
    pb: Any,
    project_id: ProjectId,
    snapshot_id: ConfigSnapshotId,
    scratch_root: Path,
) -> RunScopedEphemeralResults:
    """Run every upstream indicator once so the target's input
    resolution has populated result_sets to read. Returns the run's rowless
    (sample-grain) values, which the target's worker must be given: they are
    in no table."""
    intermediates = RunScopedEphemeralResults()
    worker = IndicatorWorker(
        project_backend=pb,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        registry=indicator_registry,
        scratch_dir=scratch_root / "deps",
        ephemeral_results=intermediates,
    )
    for spec in deps:
        worker.run_indicator(slug=spec.slug, task_id=TaskId(uuid4()))
    return intermediates


def _profile_target(
    target_slug: str,
    pb: Any,
    project_id: ProjectId,
    snapshot_id: ConfigSnapshotId,
    scratch_root: Path,
    intermediates: RunScopedEphemeralResults,
) -> cProfile.Profile:
    """Run the target indicator under cProfile and return the profile."""
    worker = IndicatorWorker(
        project_backend=pb,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        registry=indicator_registry,
        scratch_dir=scratch_root / "target",
        ephemeral_results=intermediates,
    )
    pr = cProfile.Profile()
    pr.enable()
    try:
        worker.run_indicator(slug=target_slug, task_id=TaskId(uuid4()))
    finally:
        pr.disable()
    return pr


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="cProfile a single indicator against a seeded DuckDB project"
    )
    parser.add_argument("--slug", required=True, help="indicator slug to profile")
    parser.add_argument(
        "--scale",
        default="small",
        choices=("small", "medium", "large"),
        help="synthetic dataset size; default %(default)s",
    )
    parser.add_argument(
        "--output",
        default="reports/profiles",
        help="directory for the .prof file; default %(default)s",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=30,
        help="number of top cumtime frames to print; default %(default)s",
    )
    args = parser.parse_args(argv)
    scale: Literal["small", "medium", "large"] = args.scale

    output_dir = Path(args.output).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    specs = _topo_sort_to(args.slug)
    deps, target = specs[:-1], specs[-1]
    print(  # noqa: T201 — CLI tool, prints are intentional
        f"Profiling {target.slug!r} at scale={scale}; "
        f"{len(deps)} upstream dep(s) will be primed first.",
        flush=True,
    )

    with tempfile.TemporaryDirectory(prefix="ghsci_profile_") as tmp:
        tmp_dir = Path(tmp)
        backend, pb, project_id, snapshot_id = _open_backend_seeded(
            scale=scale, tmp_dir=tmp_dir
        )
        _ = backend  # silence unused (we hold the connection alive via pb)

        scratch_root = tmp_dir / "scratch"
        intermediates = _run_dependencies(
            deps, pb, project_id, snapshot_id, scratch_root
        )
        pr = _profile_target(
            target.slug, pb, project_id, snapshot_id, scratch_root, intermediates
        )

    prof_path = output_dir / f"{target.slug}.prof"
    pr.dump_stats(str(prof_path))

    stats = pstats.Stats(pr).strip_dirs().sort_stats("cumulative")
    print(  # noqa: T201
        f"\nTop {args.top} cumulative-time frames (written to {prof_path}):\n"
    )
    stats.print_stats(args.top)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
