# Per-indicator benchmark suite

## PostgreSQL-first whole-pipeline baseline (September 2026)

PostgreSQL is the default benchmark backend, matching the application default.
Set `GHSCI_TEST_POSTGRES_DSN` to a dedicated PostGIS test database. The test
harness uses isolated schemas and removes those schemas on completion. A local
`ghsci_test` database is adopted by the existing pytest configuration when
available. Missing PostgreSQL configuration fails this benchmark rather than
silently substituting DuckDB.

```bash
# Real orchestrator, all registered indicators, followed by result reuse.
python -m pytest -q tests/perf/test_indicator_pipeline.py \
  --benchmark-json=/tmp/pipeline-postgres.json

# Larger synthetic footprint and configured indicator concurrency.
GHSCI_BENCH_SCALE=medium GHSCI_BENCH_WORKERS=2 \
  python -m pytest -q tests/perf/test_indicator_pipeline.py \
  --benchmark-json=/tmp/pipeline-postgres-medium.json

# Explicit secondary-backend coverage.
GHSCI_BENCH_BACKEND=duckdb python -m pytest -q \
  tests/perf/test_indicator_pipeline.py
```

The pipeline test drives the production orchestrator and its worker progress
adapter, including real input caches, rowless intermediate lifetime, dependency
scheduling, persistence and result-generation publication. Loader execution,
HTTP/IPC transport and serving-file generation are outside the measured scope.
The reuse case creates a fresh orchestrator and fresh phase caches, and asserts
identical result-set IDs plus no kernel or full-input-resolution phases.

Each case is a single trial. Repeat it in fresh processes for independent
measurements; do not interpret a single-round median or zero standard deviation
as statistical evidence. `first_execution` is a fresh result state, not a cold
PostgreSQL buffer cache. The JSON records the unreset database-cache condition,
versions, computation identities, harness/seeder hashes, task phases, logical
row counts, and sampled application RSS. PostgreSQL server memory is explicitly
unmeasured rather than treated as zero. Sampling runs at 10 ms and can miss short
peaks; it does not include the PostgreSQL server or claim total-system memory.

Synthetic scales are workload probes, not the named cities themselves. They
cannot certify real Turin or metropolitan routing complexity. Use the agreed
indicator-pipeline implementation plan's pinned city fixtures, equality rules,
repeated trials and resource gates before claiming a production speedup.

The per-indicator catalog sweep now shares one worker/input/artifact/intermediate
store across its topological execution order, obtained from the production
planner. Logical row counts include ephemeral results instead of incorrectly
reporting zero stored rows as zero computed values. It remains a sequential
diagnostic; use the whole-pipeline test for scheduling/concurrency measurements.

`tests/perf/` runs one pytest-benchmark measurement per registered
indicator. The suite is **informational only** — no fail-on-regression
gate. It is **not** in the `test-fast` / `test-pre-merge` / `test-all`
chain. Run it explicitly via `make test-perf` when investigating
performance.

## What it measures

Each parametrised invocation runs
`IndicatorWorker.run_indicator(slug=...)` on a session-scoped
PostgreSQL-backed project (or explicitly selected DuckDB) pre-seeded with synthetic city data. The
synthetic city is in metres (100 m cells and street segments) since 2026-12-25; its
timings do not compare with earlier ones, whose coordinates were degrees. The
benchmark captures:

- Wall-clock time (`mean`, `median`, `min`, `stddev`) via pytest-benchmark
- Optional Python-tracked peak allocation (`tracemalloc`, not resident memory)
- Number of indicator-result rows produced
- Dataset dimensions (grid_cells, sample_points)
- Spec metadata (category, computation_kind, result_grain, value_type)

The catalog sweep is intentionally a broad smoke benchmark. Quantitative
acceptance of a shared execution-path optimization uses the separate
production-shaped certification harness described below; a tiny synthetic
catalog run is not city-scale evidence.

## Execution-class certification

`tests/perf/certify_indicator_execution.py` measures a physical execution
class against one immutable DuckDB fixture. Two classes are certified:
`relational_rollup.mean` (`--indicator-slug local_walkability`, covering the
thirteen generated grid rollups) and `relational_rollup.weighted_mean`
(`--indicator-slug pop_walkability`, covering the thirteen population-weighted
regional rollups). Each writes its own report — the slug is part of the output
filename because the two are different certificates.

Unlike the catalog sweep, certification:

- creates 1.38 million sample points for the `melbourne` scale using set-based
  SQL rather than slow Python row construction;
- clones the same fixture for every trial so duplicate guards and mutations
  cannot contaminate later measurements;
- runs the production `IndicatorWorker` path in a subprocess;
- samples process-tree RSS externally, avoiding `tracemalloc` timing bias;
- records existing task phase telemetry;
- validates the mean independently;
- snapshots canonical result rows so structure/flags are exact and floating
  values must match the declared `1e-12` tolerance; and
- compares a candidate against explicit relative and absolute time/memory gates.

```bash
# Fast local smoke (200 cells / 1,200 points) — about 3 s end to end.
make test-perf-certify CERT_SCALE=small CERT_TRIALS=3

# The weighted class.
make test-perf-certify CERT_SCALE=small CERT_SLUG=pop_walkability

# Production-shaped baseline (13,000 cells / 1.38M points).
make test-perf-certify CERT_SCALE=melbourne CERT_TRIALS=5

make test-perf-certify-compare BASELINE=... CANDIDATE=... CERT_MODE=regression
```

### Two modes, because there are two questions

`compare` answers one of two different questions and the budgets are not the
same. Conflating them is why this could not gate anything for a long time.

| Mode | Question | Wall budget | Same commit vs itself |
|---|---|---|---|
| `improvement` | did this optimization deliver? | ratio <= class target (0.20 default) | **fails**, by design |
| `regression` | did an unrelated change make things worse? | ratio <= 1.15 | passes |

`improvement` is for certifying one change against the commit it replaces.
`regression` is what a gate runs. Correctness is checked identically in both: a
candidate with different rows, flags or structure is never certified, however
fast it got.

Absolute budgets (p95 wall, incremental RSS, fingerprint) are deployment limits.
In `improvement` they are unconditional. In `regression` they fire only if the
**baseline was within budget** — a baseline that already breached one is a
pre-existing condition, and a gate that stays red for something no commit caused
gets switched off, taking the real signal with it.

| Metric | `improvement` gate | `regression` gate |
|---|---:|---:|
| median wall time | >= 5x faster | <= 1.15x slower |
| median incremental peak RSS | >= 75% lower | <= 1.15x higher |
| p95 wall time | <= 5 s | <= 5 s, if the baseline was |
| incremental peak RSS | <= 1 GiB | <= 1 GiB, if the baseline was |
| fingerprint phase | <= 250 ms | <= 250 ms, if the baseline was |
| canonical results | exact structure/flags; numeric parity at `1e-12` | identical |

### Measured variance decides the gate scale

The original plan required benchmark variance below 10% before any gate could be
trusted. Measured, five independent certifications of one unchanged commit on
one machine:

| Scale | wall spread | incremental RSS spread |
|---|---:|---:|
| `small` (200 cells / 1,200 points) | 2.6% | **12.4%** |
| `melbourne` (13,000 cells / 1.38M points) | 5.8% | **4.7%** |

Small-scale RSS varies more than the 15% regression budget can absorb, so a gate
built on it would fail at random. City scale is both steadier and more
representative, and — the reason the smaller fixture looked attractive in the
first place — it is not slow: about 8 s end to end including the 1.38M-row
fixture build. **The gates therefore run at `melbourne`, not `small`.** The small
fixture remains useful as a local smoke test.

### Ratio gates are machine-relative

**A committed report cannot gate a different machine.** The wall and RSS gates
are `candidate / baseline`, so a runner twice as slow as the one that produced
the baseline fails every comparison regardless of what changed. A pull-request
gate must therefore measure the merge base AND the head **in the same job on the
same runner**; at ~3 s per small-scale certification that is affordable. Only a
scheduled job pinned to stable hardware can meaningfully compare against a
stored report.

What IS machine-independent, and belongs in a pull-request gate as ordinary unit
tests: the canonical result parity, and the execution-class and
input-strategy contract in `tests/unit/test_catalog_execution_contract.py`.

Reports record both a semantic fixture identity and the physical file SHA-256.
The physical checksum is verified once, before the trials, and detects a fixture
edited after preparation; the trials themselves run on clones. The semantic
identity hashes the scale dimensions **and the seeder's own source**, so editing
the seeding SQL without bumping `FIXTURE_GENERATOR_VERSION` can no longer leave
two semantically different fixtures sharing an identity. That is also what makes
cross-machine comparison legitimate: two runners cannot share a fixture file, but
the seeder is deterministic (`uuid5` + set-based SQL), so equal identity means
equal data.

Reports also carry `trials` and `min_rss_samples`. Read them: `p95_wall_seconds`
over the default 3-5 trials is effectively the maximum, not a percentile, and a
low sample count means the RSS peak rests on very few observations.

The frozen Phase-0 Melbourne measurements for the deployed reference commit are
recorded in
[`baselines/indicator-execution-e99c30e.md`](baselines/indicator-execution-e99c30e.md).
**Those Phase-0/1/2 baseline files are hand-transcribed historical records, not
harness output** — their schema does not match what `_summarize_trials` emits.
Treat them as documentation of what was measured at the time; new baselines
should be the harness's own JSON, committed verbatim.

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
