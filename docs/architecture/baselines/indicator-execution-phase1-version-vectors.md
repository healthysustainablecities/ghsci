# Indicator execution certification — Phase 1 version vectors

Phase 1 replaces city-cardinality lineage materialization and row-digest scans
with transactionally maintained scoped generations. It certifies the
`relational_rollup.mean` execution class using `local_walkability` through the
production `IndicatorWorker` on the same immutable Phase 0 Melbourne fixture:
1,380,000 sample points grouped into 13,000 grid cells.

## Result

| Metric | Phase 0 | Phase 1 | Improvement |
|---|---:|---:|---:|
| Median end-to-end | 7.676 s | 0.117 s | 65.5× faster |
| p95 end-to-end | 7.701 s | 0.118 s | 65.0× faster |
| Median incremental peak RSS | 1.988 GB | 0.109 GB | 94.5% lower |
| Resolve inputs | 4.996 s | 0.049 s | 101.9× faster |
| Audit fingerprint | 2.196 s | 0.000030 s | 74,132× faster |
| Kernel | 0.022 s | 0.016 s | — |
| Persist results | 0.048 s | 0.047 s | — |

Five measured trials, each in a fresh subprocess and database clone, passed
all relative and absolute time and memory gates. The worker produced the same
13,000 structural rows and quality flags; every numeric value matched the
Phase 0 canonical result at `rtol=1e-12`, `atol=1e-12`.

The result demonstrates that the improvement comes from the shared execution
architecture rather than a `local_walkability` kernel patch. The same physical
path is used by all thirteen `relational_rollup.mean` indicators. Weighted
rollups use the same version-vector mechanism with additional scoped weight and
multiplier terms and are protected by focused parity and invalidation tests.

Machine-readable measurements are in
[`indicator-execution-phase1-version-vectors.json`](indicator-execution-phase1-version-vectors.json).
