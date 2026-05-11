# Per-indicator benchmark suite

`tests/perf/` runs one pytest-benchmark measurement per registered
indicator. The suite is **informational only** — no fail-on-regression
gate. It is **not** in the `test-fast` / `test-pre-merge` / `test-all`
chain. Run it explicitly via `make test-perf` when investigating
performance.

## What it measures

Each parametrised invocation runs
`IndicatorWorker.run_indicator(slug=...)` on a session-scoped
DuckDB-backed project pre-seeded with synthetic city data. The
benchmark captures:

- Wall-clock time (`mean`, `median`, `min`, `stddev`) via pytest-benchmark
- Peak resident memory (stdlib `tracemalloc`)
- Number of indicator-result rows produced
- Dataset dimensions (grid_cells, sample_points)
- Spec metadata (category, computation_kind, result_grain, value_type)

Single-shot timing (`rounds=1, iterations=1`) per indicator: the
worker's duplicate-run guard short-circuits second invocations, so
multi-round timing would measure cache lookups rather than kernel
cost. At the seconds-to-minutes timescales we care about, single-shot
jitter is small.

## How to run it

```bash
# Small dataset (~200 cells, ~5s seed, ~25s total). Default.
make test-perf

# Las-Palmas-equivalent (~5000 cells, ~30s seed, ~5min total)
GHSCI_BENCH_SCALE=medium make test-perf

# Stress (~50000 cells, ~5min seed, ~30min total)
GHSCI_BENCH_SCALE=large make test-perf

# Single-indicator iteration during development
pytest tests/perf/test_indicator_benchmarks.py::test_indicator_end_to_end[population_per_sqkm] \
    -v --benchmark-only

# Compare two committed JSONs
make test-perf-compare A=reports/benchmarks/<old>.json B=reports/benchmarks/<new>.json
```

JSON output lands in `reports/benchmarks/<timestamp>.json`. The
markdown summary renderer:

```bash
python3 scripts/render_benchmark_summary.py reports/benchmarks/<latest>.json
```

writes `reports/benchmarks/summary.md` and echoes the table.

## How to add a benchmark for a new indicator

**There is nothing to add.** The benchmark file
(`tests/perf/test_indicator_benchmarks.py`) parametrises over
`indicator_registry.all_specs()` in topological dependency order.
Every `@indicator`-decorated kernel auto-registers and appears in the
next run.

If the new indicator depends on data the synthetic builder does not
yet produce (a feature type, an observation key, a relationship
kind), extend `src/ghsci/testing/synthetic.py`'s `seed_synthetic_city`
to write those rows alongside the existing population + distance +
density observations.

## File layout

| Path | Role |
|------|------|
| `tests/perf/test_indicator_benchmarks.py` | The single parametrised test (45 invocations) |
| `tests/perf/conftest.py` | Session fixture: DuckDB-backed project + seed |
| `src/ghsci/testing/synthetic.py` | `seed_synthetic_city` builder |
| `scripts/render_benchmark_summary.py` | JSON → Markdown table |
| `reports/benchmarks/<timestamp>.json` | pytest-benchmark output |
| `reports/benchmarks/summary.md` | Latest rendered table |

## Backend choice

DuckDB-exclusive. MemoryBackend's `list_current_observations` is an
O(N) scan over the entire observation dict (no `feature_type_slug`
filtering — the parameter is `del`d on line 109 of
`src/ghsci/storage/memory/observation.py`); production uses DuckDB,
benchmarks should reflect production.

## Sample observations from the small-scale baseline

The first run on 196 grid_cells + 1176 sample_points surfaced:

- **Family 1 sample-point access scores (~440-525 ms each)** dominate
  the runtime. Every `sp_access_*` indicator pays a similar cost even
  though each reads a distinct observation attribute_key — suggesting
  a per-call DuckDB-query overhead is the shared bottleneck, not the
  kernel math.
- **Composites (`sp_daily_living_score`, `sp_walkability_index`,
  ~545-600 ms each)** add ~60-150 ms on top of their dependencies —
  indicator-result-set lookups + grouping.
- **`pop_*` family-5 city roll-ups (~85-100 ms each)** are the cheapest:
  small upstream result_sets, single-row output.
- **`population_per_sqkm` ~100 ms** — the baseline simple kernel.

These numbers are sensitive to scale + machine; treat them as
relative-cost signal, not absolute benchmarks.
