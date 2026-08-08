# Indicator worker-count benchmark — Turin, 2026-08-08

Measured after the pipeline-performance phases landed (shared input cache,
shared routing preparation, digest reuse check, loader no-op reuse), i.e. on
the workload shape production now runs. Method: isolated copy of the Turin
project per configuration (dev instance untouched), indicator result sets
wiped to force a full 55-kernel recompute, PMTiles disabled to keep the tile
build out of the phase wall, `GHSCI_EXECUTOR__INDICATOR_WORKERS` set per run.
Machine: the same Apple-silicon host as the 2026-08-07 pipeline review.

| workers | phase wall (s) | Σ db lock wait (s) | Σ kernel (s) | task p50 (s) | task p95 (s) | peak ru_maxrss (GB) |
|--------:|---------------:|-------------------:|-------------:|-------------:|-------------:|--------------------:|
| 1 | **85.72** | 0.0 | 45.2 | 0.64 | 4.71 | **3.76** |
| 2 | 86.67 | 25.1 | 88.9 | 1.93 | 14.18 | 3.91 |
| 4 | 85.35 | 83.6 | 165.5 | 2.81 | 21.04 | 4.09 |
| 8 | 83.93 | 314.2 | 230.3 | 6.50 | 29.47 | 4.56 |

All runs: 55/55 kernels computed, zero non-succeeded tasks.

## Reading

- **Wall time is flat** (83.9–86.7 s, within run-to-run noise) at every
  worker count. Concurrency buys nothing on this workload.
- The phase is serialized by construction: the neighbourhood-density
  computation is a single-flight memo every density producer waits on
  (~45 s of the Σ kernel at 1 worker is dominated by it), and every DuckDB
  statement — reads included — passes through the process-wide
  serialization lock that exists to protect the spatial extension's native
  state.
- Extra workers therefore only manufacture waste: accumulated lock wait
  grows 0 → 314 s from 1 → 8 workers, per-kernel time inflates ~4× from
  contention (Σ kernel 45.2 → 230.3 s for identical work), and peak RSS
  rises 0.8 GB.

## Decision

`ExecutorSettings.indicator_workers` default: `max(1, min(4, cpus-1))` → **1**.
Same speed, lowest memory, zero lock churn, cleanest telemetry. The setting
remains an operator override (`GHSCI_EXECUTOR__INDICATOR_WORKERS`) for
workloads whose kernels are proven lock-light. Resource-class scheduling
(the review's P10 stretch idea) is not implemented: with a flat wall curve
there is no co-scheduling pathology for it to fix.
