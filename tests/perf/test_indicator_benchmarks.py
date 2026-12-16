"""One end-to-end benchmark per registered indicator.

The whole point of this module is **one** parametrised test function
that pytest-benchmark explodes into catalog-wide measurements — one
per registered ``@indicator``. Adding a new indicator to the catalog
automatically adds a benchmark; there is nothing per-indicator to
write here.

Timings exclude ``tracemalloc`` — it inflated the whole suite 3.96x and
distorted the per-indicator ranking. Set ``GHSCI_BENCH_MEMORY=1`` for a
separate run that reports ``peak_kb`` and whose timings are meaningless.
See the comment in ``test_indicator_end_to_end`` for the measurements.

Each measurement runs the production path
(``IndicatorWorker.run_indicator``) against a session-scoped seeded
PostgreSQL project (DuckDB is an explicit secondary mode). The worker:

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

import os
import tracemalloc
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.planner import catalog_execution_order
from ghsci.indicators.worker import IndicatorWorker
from ghsci.storage.ids import TaskId
from tests._support.indicator_results import stored_values

_SPECS_IN_TOPO_ORDER = [
    indicator_registry.get_spec(slug) for slug in catalog_execution_order()
]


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
    benchmark_worker: IndicatorWorker,
    benchmark_backend: str,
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

    worker = benchmark_worker

    # Peak memory needs tracemalloc active *during* the call, but tracemalloc
    # hooks every allocation and this path allocates heavily: measured on the
    # full catalog at medium scale, wrapping the call costs 3.96x wall-clock
    # (24.8s -> 98.1s). Worse, the overhead tracks allocation count rather than
    # real work (1.01x-5.21x across indicators), so it silently reorders the
    # ranking by up to 16 positions — the suite would point at the wrong
    # bottleneck.
    #
    # The worker's duplicate-run guard returns the existing result_set on a
    # second call (verified: 735ms -> 74ms, same result_set_id), so memory
    # cannot be captured in a separate untimed pass. It is one or the other per
    # invocation, hence the opt-in: timings are honest by default, and
    # GHSCI_BENCH_MEMORY=1 gives a memory-profiling run whose *timings* should
    # be ignored.
    want_memory = os.environ.get("GHSCI_BENCH_MEMORY") == "1"
    peak_kb_holder: dict[str, int] = {}

    def _call() -> Any:
        if not want_memory:
            return worker.run_indicator(slug=spec.slug, task_id=TaskId(uuid4()))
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
    logical_rows = (result_set.lineage_json or {}).get("ephemeral_row_count")
    if logical_rows is None:
        logical_rows = len(stored_values(pb, result_set))
    benchmark.extra_info["slug"] = spec.slug
    benchmark.extra_info["category"] = spec.category
    benchmark.extra_info["computation_kind"] = spec.computation_kind
    benchmark.extra_info["result_grain"] = spec.result_grain
    benchmark.extra_info["value_type"] = spec.value_type
    benchmark.extra_info["result_rows"] = logical_rows
    benchmark.extra_info["backend"] = benchmark_backend
    benchmark.extra_info["execution_scope"] = "sequential_shared_worker"
    # Distinguishable from a real zero, so a trend renderer reading older JSON
    # does not plot "memory dropped to 0" when it merely was not measured.
    benchmark.extra_info["peak_kb"] = peak_kb_holder.get("kb", 0)
    benchmark.extra_info["peak_kb_measured"] = want_memory
    benchmark.extra_info["dataset_scale"] = counts["scale"]
    benchmark.extra_info["dataset_grid_cells"] = counts["grid_cells"]
    benchmark.extra_info["dataset_sample_points"] = counts["sample_points"]
