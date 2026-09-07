# Phase 0 — benchmark foundation and outstanding evidence

Implementation base: `d5eea2b6`. Work is isolated from the main checkout's
uncommitted loader changes on `codex/indicator-baseline`.

## Implemented

- PostgreSQL is the default benchmark backend; missing configuration fails
  explicitly. DuckDB remains an explicit secondary mode.
- Catalog measurements share their worker, inputs, routing artifacts and
  ephemeral results, so consumers can consume rowless producer outputs.
- The production catalog planner replaces duplicate benchmark topological sorting.
- A whole-phase benchmark executes the real orchestrator and worker event
  adapter, including dependency scheduling, shared-cache lifetimes, result
  persistence and atomic generation publication. It excludes loaders, HTTP/IPC
  transport and serving-file generation.
- A separately seeded reuse case creates a fresh orchestrator/store and verifies
  unchanged result-set IDs and no kernel/full-resolution telemetry.
- Reports distinguish logical output counts, Python allocations, sampled worker
  RSS and unmeasured PostgreSQL server memory. They carry runtime versions,
  fixture/harness hashes, computation identities and per-task telemetry.
- CI runs the pipeline smoke for both backends; no noisy absolute timing
  threshold was added to shared-runner CI.
- Explicit ANALYZE on only the freshly seeded benchmark schemas now prepares
  PostgreSQL statistics before timing. This last change still requires its
  PostgreSQL rerun before certification.

## Measurements so far

These are single-trial diagnostics from before explicit ANALYZE was added,
not improvement claims or final acceptance baselines. The same production
computation code was used throughout. They must not be compared across backend,
methodology or concurrency settings as if those conditions were identical.

| PostgreSQL fixture | Methodology / workers | First execution | Result reuse |
| --- | --- | ---: | ---: |
| Small: 196 cells, 1,176 origins | legacy_v0 / 1 | 1.181 s | 0.040 s |
| Medium: 4,900 cells, 29,400 origins | legacy_v0 / 1 | 66.554 s | 0.075 s |
| Small: 196 cells, 1,176 origins | v1 / 2 | 0.825 s | 0.030 s |

PostgreSQL 17.10 and PostGIS 3.5.6 were used locally. In the medium diagnostic,
`grid_sample_point_count` took 44.584 seconds, of which 44.429 seconds were input
resolution. Peak sampled application RSS was approximately 1.34 GB. This is
evidence that database preparation/query behavior needs examination before
attributing all observed latency to numerical kernels. A causal claim about
statistics requires the pending analyzed rerun and query-plan comparison.

Structured diagnostics: `benchmarks/indicator-pipeline-phase0-diagnostics.json`.

## Validation and remaining gates

- PostgreSQL catalog and whole pipeline: 51 checks passed before the statistics
  preparation addition.
- PostgreSQL v1/two-worker whole pipeline: both cases passed.
- DuckDB whole pipeline and catalog: 51 checks passed on the current changes.
- Lint and format checks passed.
- A read-only local inventory found Turin with 23,513 grid cells and 110,176
  sample points. No real-city computation or source-project mutation occurred.

Phase 0 is **not complete** until the analyzed PostgreSQL checks, independent
repeat trials, real-city isolated fixture, operator experiments and required
commit/push/merge gates are complete. No production performance target has been
certified and no indicator formula has been changed by this phase.

The requested read-only database dump for a real-city benchmark clone was
rejected by automatic approval review, which reported that the workspace was
out of credits. Do not bypass that rejection through another copy mechanism.
The real-city gate remains pending until the approval service permits the
operation. The main-branch workflow automatically deploys after successful CI;
merge and deployment status must be reported separately.
