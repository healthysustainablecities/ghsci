"""CLI: split one indicator's wall clock into named phases, with no profiler.

Companion to ``profile_indicator.py``, and deliberately not a replacement:
cProfile answers "which frames" but weights every Python call with its own
per-call overhead, so a path that is mostly native work is systematically
understated against a path that is mostly Python. On
``sp_local_nh_avg_intersection_density`` that inverted the ranking — cProfile
put per-row UUID/dict machinery near the top, while the unprofiled clock showed
the Rust bounded-Dijkstra was the single largest phase (~32%) and the row
machinery a distant contributor. Optimising the cProfile shape would have been
optimising the profiler.

This measures with ``perf_counter`` around a handful of named call sites and
reports where the time actually went, so "what should I attack" has a defensible
answer before anyone edits a kernel.

Usage::

    python3 -m tests.perf.phase_split --slug sp_walkability_index --scale medium
    python3 -m tests.perf.phase_split --slug X --probe 'mypkg.mod:func=my label'

Reads inclusive AND exclusive time. Exclusive subtracts nested probed calls, so
the exclusive column sums to at most the total and a parent phase does not hide
its children's cost. Attack the exclusive column; read the inclusive column to
understand structure.

The indicator's own kernel is timed by default (``--no-kernel`` to skip), which
is usually the difference between a useful answer and a large "unattributed"
row: on ``sp_walkability_index`` it moved unattributed from 61% to 3%. Anything
still unattributed is worker glue between the probed calls — if that row is
large, add a ``--probe``.

**The binding pitfall.** Probes patch a *binding*, not a function. A module that
did ``from x import f`` holds its own reference, so patching ``x:f`` will not see
that module's calls. Both defaults for ``_reachable_nodes`` exist for exactly
this reason. A probe that reports 0 calls is listed separately at the end: for a
probe that does not apply to the indicator that is expected, but for one that
should have fired it means the patch missed the binding the code actually calls
— re-point it at the caller's module.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from ghsci.indicators import indicator_registry
from ghsci.indicators.worker import IndicatorWorker
from ghsci.storage.ids import TaskId
from tests.perf.profile_indicator import (
    _open_backend_seeded,
    _run_dependencies,
    _topo_sort_to,
)

# (label, "module:dotted.attr"). Several probes may share a label; their times
# add. Ordered roughly as the worker executes them, which is also how they print
# when timings tie.
_DEFAULT_PROBES: tuple[tuple[str, str], ...] = (
    # --- worker pipeline ------------------------------------------------
    ("input resolution", "ghsci.indicators._input_resolver:InputResolver.resolve"),
    (
        "  feature reads",
        "ghsci.storage.duckdb.feature:DuckdbFeatureRepository.list_current_features",
    ),
    # Three bindings: the resolver reaches observations by the narrow value
    # projection on the common path, by full rows for a weighted_mean's weights,
    # and by the lineage projection under the aggregation pushdown.
    (
        "  observation reads",
        "ghsci.storage.duckdb.observation:"
        "DuckdbObservationRepository.list_current_values",
    ),
    (
        "  observation reads",
        "ghsci.storage.duckdb.observation:"
        "DuckdbObservationRepository.list_current_observations",
    ),
    (
        "  observation reads",
        "ghsci.storage.duckdb.observation:"
        "DuckdbObservationRepository.list_current_observation_lineage",
    ),
    (
        "  relationship reads",
        "ghsci.storage.duckdb.feature_relationship:"
        "DuckdbFeatureRelationshipRepository.list_relationship_lineage_by_kind",
    ),
    (
        "  relationship reads",
        "ghsci.storage.duckdb.feature_relationship:"
        "DuckdbFeatureRelationshipRepository.list_relationships_by_kind",
    ),
    ("fingerprint", "ghsci.indicators.worker:compute_input_fingerprint"),
    ("batch mapping", "ghsci.indicators.worker:to_persisted_batch"),
    ("output materialization", "ghsci.indicators.worker:_materialize_kernel_output"),
    (
        "write + complete",
        "ghsci.storage.duckdb.indicator_result:"
        "DuckdbIndicatorResultRepository.write_results_and_complete",
    ),
    (
        "  fk validation",
        "ghsci.storage.duckdb.indicator_result:validate_feature_ids_exist",
    ),
    ("  arrow insert", "ghsci.storage.duckdb.indicator_result:bulk_insert_arrow"),
    # --- accessibility kernels (silent for indicators that do not route) --
    ("routing prep", "ghsci.indicators.builtins.accessibility:_prepare_routing"),
    (
        "density pass",
        "ghsci.indicators.builtins.accessibility:_compute_density_per_sample",
    ),
    (
        "  node attrs",
        "ghsci.indicators.builtins.accessibility:_build_density_node_attrs",
    ),
    # Both bindings: accessibility did `from ._accessibility_core import
    # _reachable_nodes`, so patching only the defining module misses every call.
    # The batch entry is the one that fires on the density path; the single-source
    # pair stays because the interpolation fallback still uses it.
    (
        "  dijkstra (batched)",
        "ghsci.indicators.builtins.accessibility:_reachable_nodes_batch",
    ),
    (
        "  dijkstra (batched)",
        "ghsci.indicators.builtins._accessibility_core:_reachable_nodes_batch",
    ),
    ("  dijkstra", "ghsci.indicators.builtins.accessibility:_reachable_nodes"),
    ("  dijkstra", "ghsci.indicators.builtins._accessibility_core:_reachable_nodes"),
)


@dataclass
class _Phase:
    label: str
    inclusive_s: float = 0.0
    exclusive_s: float = 0.0
    calls: int = 0
    targets: list[str] = field(default_factory=list)


class _Recorder:
    """Wraps call sites and accumulates inclusive/exclusive time per label."""

    def __init__(self) -> None:
        self.phases: dict[str, _Phase] = {}
        # One frame per active probed call, each accumulating the time its
        # nested probed calls consumed.
        self._stack: list[list[float]] = []
        self._undo: list[tuple[Any, str, Any]] = []

    def install(self, label: str, target: str) -> str | None:
        """Patch ``module:dotted.attr``. Returns an error string, or None."""
        module_path, _, attr_path = target.partition(":")
        if not attr_path:
            return f"{target!r} is not 'module:attr'"
        try:
            owner: Any = importlib.import_module(module_path)
        except ImportError as exc:
            return f"{target!r}: {exc}"
        parts = attr_path.split(".")
        try:
            for part in parts[:-1]:
                owner = getattr(owner, part)
            original = getattr(owner, parts[-1])
        except AttributeError as exc:
            return f"{target!r}: {exc}"

        phase = self.phases.setdefault(label, _Phase(label))
        phase.targets.append(target)

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            frame = [0.0]
            self._stack.append(frame)
            started = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                elapsed = time.perf_counter() - started
                self._stack.pop()
                phase.inclusive_s += elapsed
                phase.exclusive_s += elapsed - frame[0]
                phase.calls += 1
                if self._stack:
                    self._stack[-1][0] += elapsed

        setattr(owner, parts[-1], wrapper)
        self._undo.append((owner, parts[-1], original))
        return None

    def install_kernel_probe(self, registry: Any, slug: str) -> None:
        """Time the indicator kernel itself, which no attribute patch reaches.

        The worker resolves it as ``registry.get(slug)``, so the wrap goes on the
        lookup. Kernels are generator functions, so timing only the call would
        measure generator *creation* — a few microseconds — and attribute all the
        real work to "unattributed". The wrapper therefore drives the iterable to
        a list inside the timed region. The worker does ``list(kernel(...))`` on
        the very next line, so this is equivalent there; it would not be for a
        hypothetical caller that consumed the kernel lazily.
        """
        original_get = registry.get
        phase = self.phases.setdefault("kernel", _Phase("kernel"))
        phase.targets.append(f"registry.get({slug!r})")

        def get(requested_slug: str, *args: Any, **kwargs: Any) -> Any:
            kernel = original_get(requested_slug, *args, **kwargs)
            if requested_slug != slug:
                return kernel

            def timed_kernel(*a: Any, **k: Any) -> Any:
                frame = [0.0]
                self._stack.append(frame)
                started = time.perf_counter()
                try:
                    result = kernel(*a, **k)
                    if not isinstance(result, list):
                        result = list(result)
                    return result
                finally:
                    elapsed = time.perf_counter() - started
                    self._stack.pop()
                    phase.inclusive_s += elapsed
                    phase.exclusive_s += elapsed - frame[0]
                    phase.calls += 1
                    if self._stack:
                        self._stack[-1][0] += elapsed

            # The worker reads __indicator_spec__ off whatever this returns.
            timed_kernel.__indicator_spec__ = (  # type: ignore[attr-defined]
                kernel.__indicator_spec__
            )
            return timed_kernel

        registry.get = get  # type: ignore[method-assign]
        self._undo.append((registry, "get", original_get))

    def uninstall(self) -> None:
        for owner, attr, original in reversed(self._undo):
            setattr(owner, attr, original)
        self._undo.clear()


def _parse_probe(raw: str) -> tuple[str, str]:
    """``'module:attr=label'`` -> ``(label, 'module:attr')``; label optional."""
    target, sep, label = raw.partition("=")
    return (label.strip() if sep and label.strip() else target, target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Split one indicator's wall clock into named phases using "
            "perf_counter (no profiler overhead distorting native vs Python work)"
        )
    )
    parser.add_argument("--slug", required=True, help="indicator slug to measure")
    parser.add_argument(
        "--scale",
        default="small",
        choices=("small", "medium", "large"),
        help="synthetic dataset size; default %(default)s",
    )
    parser.add_argument(
        "--probe",
        action="append",
        default=[],
        metavar="MODULE:ATTR[=LABEL]",
        help="extra call site to time; repeatable",
    )
    parser.add_argument(
        "--only-custom",
        action="store_true",
        help="time only --probe sites, skipping the built-in worker phases",
    )
    parser.add_argument(
        "--no-kernel",
        action="store_true",
        help=(
            "do not time the kernel; the kernel probe materializes the kernel's "
            "iterable inside the timed region (see install_kernel_probe)"
        ),
    )
    parser.add_argument(
        "--json", dest="json_path", default=None, help="also write results as JSON"
    )
    args = parser.parse_args(argv)
    scale: Literal["small", "medium", "large"] = args.scale

    probes: list[tuple[str, str]] = [] if args.only_custom else list(_DEFAULT_PROBES)
    probes.extend(_parse_probe(raw) for raw in args.probe)

    specs = _topo_sort_to(args.slug)
    deps, target = specs[:-1], specs[-1]
    print(  # noqa: T201 — CLI tool, prints are intentional
        f"Measuring {target.slug!r} at scale={scale}; "
        f"{len(deps)} upstream dep(s) primed first (untimed).",
        flush=True,
    )

    recorder = _Recorder()
    with tempfile.TemporaryDirectory(prefix="ghsci_phase_") as tmp:
        tmp_dir = Path(tmp)
        backend, pb, project_id, snapshot_id = _open_backend_seeded(
            scale=scale, tmp_dir=tmp_dir
        )
        _ = backend  # hold the connection alive via pb

        scratch_root = tmp_dir / "scratch"
        if deps:
            _run_dependencies(deps, pb, project_id, snapshot_id, scratch_root)

        # Patch only AFTER the dependencies are primed, so their work is not
        # folded into the target's phases.
        problems = [
            err
            for label, spec in probes
            if (err := recorder.install(label, spec)) is not None
        ]
        for problem in problems:
            print(f"  warning: skipped probe {problem}", flush=True)  # noqa: T201
        if not args.no_kernel:
            recorder.install_kernel_probe(indicator_registry, target.slug)

        worker = IndicatorWorker(
            project_backend=pb,
            project_id=project_id,
            config_snapshot_id=snapshot_id,
            registry=indicator_registry,
            scratch_dir=scratch_root / "target",
        )
        try:
            started = time.perf_counter()
            worker.run_indicator(slug=target.slug, task_id=TaskId(uuid4()))
            total_s = time.perf_counter() - started
        finally:
            recorder.uninstall()

    measured = [p for p in recorder.phases.values() if p.calls]
    silent = [p for p in recorder.phases.values() if not p.calls]
    total_ms = total_s * 1000

    print(f"\n{target.slug} @ {scale}: {total_ms:.0f} ms total\n")  # noqa: T201
    print(  # noqa: T201
        f"{'phase':30} {'excl ms':>9} {'incl ms':>9} {'% excl':>8} {'calls':>8}"
    )
    print("-" * 68)  # noqa: T201
    for phase in sorted(measured, key=lambda p: -p.exclusive_s):
        print(  # noqa: T201
            f"{phase.label:30} {phase.exclusive_s * 1000:9.1f} "
            f"{phase.inclusive_s * 1000:9.1f} "
            f"{phase.exclusive_s / total_s * 100:7.1f}% {phase.calls:8d}"
        )
    attributed_s = sum(p.exclusive_s for p in measured)
    unattributed_s = total_s - attributed_s
    print("-" * 68)  # noqa: T201
    print(  # noqa: T201
        f"{'unattributed':30} {unattributed_s * 1000:9.1f} {'':>9} "
        f"{unattributed_s / total_s * 100:7.1f}%"
    )

    if silent:
        # Not necessarily a fault: most indicators never touch the accessibility
        # kernels. It IS the first thing to check when a phase you expected to
        # see is missing — see the binding pitfall in the module docstring.
        print(  # noqa: T201
            "\nprobes that never fired (not applicable here, or patched a "
            "binding the caller does not use):"
        )
        for phase in silent:
            print(f"  {phase.label:28} {', '.join(phase.targets)}")  # noqa: T201

    if args.json_path:
        payload = {
            "slug": target.slug,
            "scale": scale,
            "total_ms": total_ms,
            "unattributed_ms": unattributed_s * 1000,
            "phases": [
                {
                    "label": p.label,
                    "exclusive_ms": p.exclusive_s * 1000,
                    "inclusive_ms": p.inclusive_s * 1000,
                    "calls": p.calls,
                }
                for p in sorted(measured, key=lambda p: -p.exclusive_s)
            ],
        }
        out = Path(args.json_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, indent=2))
        print(f"\nwrote {out}")  # noqa: T201

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
