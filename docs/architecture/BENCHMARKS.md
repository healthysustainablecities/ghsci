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

The catalog sweep is intentionally a broad smoke benchmark. Quantitative
acceptance of a shared execution-path optimization uses the separate
production-shaped certification harness described below; a tiny synthetic
catalog run is not city-scale evidence.

## Execution-class certification

`tests/perf/certify_indicator_execution.py` measures a physical execution
class against one immutable DuckDB fixture. It currently certifies the
sample-point to grid-cell mean class represented by `local_walkability`, which
also covers the other twelve generated grid rollups.

Unlike the catalog sweep, certification:

- creates 1.38 million sample points for the `melbourne` scale using set-based
  SQL rather than slow Python row construction;
- clones the same fixture for every trial so duplicate guards and mutations
  cannot contaminate later measurements;
- runs the production `IndicatorWorker` path in a subprocess;
- samples process-tree RSS externally, avoiding `tracemalloc` timing bias;
- records existing task phase telemetry;
- validates the SQL mean independently;
- snapshots canonical result rows so structure/flags are exact and floating
  values must match the declared `1e-12` tolerance; and
- compares a candidate against explicit relative and absolute time/memory gates.

```bash
# Fast local smoke (200 cells / 1,200 points).
make test-perf-certify CERT_SCALE=small CERT_TRIALS=3

# Production-shaped baseline (13,000 cells / 1.38M points).
make test-perf-certify CERT_SCALE=melbourne CERT_TRIALS=5

# The baseline and candidate must use the SAME fixture file.
make test-perf-certify-compare \
  BASELINE=reports/certification/baseline.json \
  CANDIDATE=reports/certification/candidate.json
```

The first certification class has these Phase-0 acceptance budgets:

| Metric | Candidate gate |
|---|---:|
| median wall time | at least 5x faster than baseline |
| p95 wall time | <= 5 s |
| median incremental peak RSS | at least 75% lower than baseline |
| incremental peak RSS | <= 1 GiB |
| fingerprint phase | <= 250 ms |
| canonical results | exact structure/flags; numeric parity at `1e-12` |

Reports record both a semantic fixture identity and the physical file SHA-256.
The physical checksum detects mutation during one run; deterministic feature
IDs and the semantic identity allow the same fixture definition to be rebuilt
on another commit. Comparison refuses different semantic fixtures even when
their dimensions happen to match.

The frozen Phase-0 Melbourne measurements for the deployed reference commit are
recorded in
[`baselines/indicator-execution-e99c30e.md`](baselines/indicator-execution-e99c30e.md).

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

## How to profile a single indicator

The benchmark suite measures wall-clock. To see **where** each
indicator's wall-clock goes — input fetch, fingerprint hash, kernel
math, persist, third-party libs — use the cProfile CLI:

```bash
# Profile one indicator end-to-end at Las-Palmas-equivalent scale.
# Upstream dependencies are run (untimed) first so the target's input
# resolution finds populated result_sets.
python3 -m tests.perf.profile_indicator \
    --slug sp_daily_living_score \
    --scale medium \
    --output reports/profiles/

# Render the .prof as a by-module Markdown breakdown.
python3 scripts/render_profile.py reports/profiles/sp_daily_living_score.prof
```

The renderer groups frames into eleven buckets (`kernel`, `worker`,
`storage/duckdb`, `pyproj/shapely`, `json`, `pydantic`, etc.) so the
IO-vs-compute split is one glance. Open the raw `.prof` in
[snakeviz](https://jiffyclub.github.io/snakeviz/) for a flame graph.

`--scale small` is the default; use `medium` for realistic numbers
and `large` for stress investigations. Each profile session opens
its own tmp DuckDB project (no state leakage between profiles).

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

DuckDB-exclusive. DuckDB is the single v1 persistence implementation
(the in-memory test adapter was removed — see
`docs/adr/0001-eliminate-in-memory-storage-adapter.md`) and is what
production runs, so benchmarks reflect production by construction.

## Baseline numbers (post-fix, May 2026)

The first run surfaced an N+1 INSERT loop in
`write_indicator_results` that cost ~316ms per sample-point indicator
(commit `89c11e5` replaced it with batched `INSERT ... VALUES`,
3-6x speedup). These are the post-fix numbers.

### Small scale — 196 grid_cells, 1 176 sample_points (~17 s sweep)

| Tier | Range | Examples |
|---|---|---|
| city roll-ups (Family 5 `pop_*`) | 82-87 ms | `pop_walkability`, `pop_nh_pop_density` |
| grid aggregations (Family 4 `local_*` / `pct_*`) | 112-140 ms | `local_walkability`, `pct_access_500m_*` |
| sample-point direct (Family 1-2 `sp_access_*`, `sp_local_nh_*`) | 149-175 ms | `sp_access_fresh_food_market_score` |
| sample-point composites (Family 3) | 263-313 ms | `sp_daily_living_score`, `sp_walkability_index` |
| baseline (`population_per_sqkm`) | 53 ms | simple direct kernel |

### Medium scale — 4 900 grid_cells, 29 400 sample_points (~7m26s sweep, Las-Palmas-equivalent)

| Tier | Range | Examples |
|---|---|---|
| city roll-ups (Family 5 `pop_*`) | 1.2-2.5 s | small upstream result_sets |
| grid aggregations (Family 4 `local_*` / `pct_*`) | 1.5-3 s | 4 900 grid_cell input rows |
| sample-point direct (Family 1-2) | 3.9-4.3 s | 29 400 sample_point input rows |
| sample-point composites (Family 3) | 7.5-9.0 s | multi-input upstream materialization |
| baseline (`population_per_sqkm`) | ~1 s | |

These numbers are sensitive to scale + machine; treat them as
relative-cost signal. The medium baseline shows the realistic apply
cost ≈ 7 minutes for the full 45-indicator sweep on a Las-Palmas-
sized city — useful when sizing capacity for batch runs.

### Known optimization candidates (not yet addressed)

1. **Composites materialize all sample-point inputs in memory** (~260 MB
   peak for 29k SPs). Streaming the iterator through the kernel
   instead of `list()`-ing would drop memory and slightly improve
   wall-clock.
2. **`feature.bulk_insert_features` is per-row** (with retire-then-
   insert logic per row). Same N+1 pattern that `write_indicator_results`
   had, but only paid once during the loader chain — not per
   indicator. Lower priority.
3. **`observation.bulk_upsert_current_observations`** — same per-row
   pattern. Affects the loader chain not indicators.
