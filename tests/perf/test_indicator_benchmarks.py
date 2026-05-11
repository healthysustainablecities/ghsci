"""One end-to-end benchmark per registered indicator.

The whole point of this module is **one** parametrised test function
that pytest-benchmark explodes into 45 individual measurements — one
per registered ``@indicator``. Adding a new indicator to the catalog
automatically adds a benchmark; there is nothing per-indicator to
write here.

Each measurement runs the production path
(``IndicatorWorker.run_indicator``) against a session-scoped seeded
DuckDB project. The worker:

- fetches every input declared on the spec (features, observations,
  upstream indicator result_sets),
- computes the fingerprint,
- runs the kernel,
- persists rows.

The benchmark measures all of it together — that's what an apply
pays for. Pure-kernel-only timing is **out of scope** for v1 (the
user-decided scope, recorded in the plan file).

Statistical confidence is **single-shot**: each indicator runs once
under ``benchmark.pedantic(rounds=1, iterations=1)``. The worker's
duplicate-run guard short-circuits second invocations, so multi-round
timing would measure cache lookups rather than kernel cost. At the
seconds-to-minutes timescales we care about, single-shot jitter is
small relative to the signal; statistical robustness lands in a
follow-up if we ever need to split a 5%-vs-7% regression hair.

Parametrisation runs indicators in **topological dependency order**
so composites find their upstream result_sets already populated by
prior benchmarks in the same session. This is critical: a composite
benchmarked before its dependencies would fail with
``IndicatorWorkerError`` on missing-upstream-result_set, not just
produce a misleading number.
"""

from __future__ import annotations

import tracemalloc
from collections import defaultdict
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.worker import IndicatorWorker
from ghsci.storage.ids import TaskId


def _topo_sort_specs() -> list[IndicatorSpec]:
    """Return registered indicator specs in topological order
    (dependencies before consumers). Uses Kahn's algorithm against
    the manifest's ``IndicatorDependencyRow`` edges.

    Indicators with no dependencies appear first, sorted by slug for
    deterministic ordering across runs. The result is parametrize-
    safe: pytest-benchmark IDs (slugs) remain stable across runs."""
    specs = list(indicator_registry.all_specs())
    by_slug = {s.slug: s for s in specs}

    # Build dependency edges from each spec's IndicatorResultInput
    # declarations. depends_on[slug] = {set of upstream slugs that
    # must run first}.
    depends_on: dict[str, set[str]] = defaultdict(set)
    for spec in specs:
        for input_obj in spec.inputs.values():
            if isinstance(input_obj, IndicatorResultInput):
                depends_on[spec.slug].add(input_obj.dependency_indicator_slug)

    # Kahn's algorithm.
    incoming = {s.slug: set(depends_on[s.slug]) for s in specs}
    ready = sorted([slug for slug, ups in incoming.items() if not ups])
    out_order: list[str] = []
    while ready:
        slug = ready.pop(0)
        out_order.append(slug)
        for downstream, ups in incoming.items():
            if slug in ups:
                ups.remove(slug)
                if not ups and downstream not in out_order:
                    ready.append(downstream)
        ready.sort()
    if len(out_order) != len(specs):
        # Cycle detected — the indicator catalog has a violation. This
        # is a structural bug in the catalog, not a benchmark bug.
        missing = set(by_slug) - set(out_order)
        raise RuntimeError(
            f"indicator dependency cycle detected; not orderable: {sorted(missing)}"
        )
    return [by_slug[slug] for slug in out_order]


_SPECS_IN_TOPO_ORDER = _topo_sort_specs()


@pytest.mark.performance
@pytest.mark.parametrize(
    "spec",
    _SPECS_IN_TOPO_ORDER,
    ids=lambda s: s.slug,
)
def test_indicator_end_to_end(
    spec: IndicatorSpec,
    seeded_project_backend: tuple[Any, Any, Any, Any, dict[str, int]],
    benchmark: Any,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Run ``IndicatorWorker.run_indicator`` once for this indicator,
    timed under pytest-benchmark with stdlib tracemalloc capturing
    peak memory.

    The benchmark mutates the project state (a new
    ``indicator_result_set`` lands). That is by design — composites
    later in the topo order read these rows. The session-scoped
    fixture is fresh per pytest invocation; no cross-session pollution.
    """
    _backend, pb, project_id, snapshot_id, counts = seeded_project_backend

    scratch_dir: Path = tmp_path_factory.mktemp(f"bench_scratch_{spec.slug}")
    worker = IndicatorWorker(
        project_backend=pb,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        registry=indicator_registry,
        scratch_dir=scratch_dir,
    )

    # tracemalloc captures peak memory during the timed call. We
    # start it INSIDE the benchmark callable so the per-call peak is
    # accurate, but stop+report outside the timed block so the
    # measurement doesn't include teardown.
    peak_kb_holder: dict[str, int] = {}

    def _call() -> Any:
        tracemalloc.start()
        try:
            result = worker.run_indicator(slug=spec.slug, task_id=TaskId(uuid4()))
            _, peak_bytes = tracemalloc.get_traced_memory()
            peak_kb_holder["kb"] = peak_bytes // 1024
            return result
        finally:
            tracemalloc.stop()

    # Single-shot timing — see module docstring for the rationale.
    result_set = benchmark.pedantic(_call, rounds=1, iterations=1)

    # Attach metadata to the benchmark's JSON output. pytest-benchmark
    # stashes extra_info verbatim in .benchmarks/<machine>/...json,
    # so downstream summary renderers can read it back.
    rows = pb.indicator_result.list_results(result_set.id)
    benchmark.extra_info["slug"] = spec.slug
    benchmark.extra_info["category"] = spec.category
    benchmark.extra_info["computation_kind"] = spec.computation_kind
    benchmark.extra_info["result_grain"] = spec.result_grain
    benchmark.extra_info["value_type"] = spec.value_type
    benchmark.extra_info["result_rows"] = len(rows)
    benchmark.extra_info["peak_kb"] = peak_kb_holder.get("kb", 0)
    benchmark.extra_info["dataset_scale"] = counts["scale"]
    benchmark.extra_info["dataset_grid_cells"] = counts["grid_cells"]
    benchmark.extra_info["dataset_sample_points"] = counts["sample_points"]
