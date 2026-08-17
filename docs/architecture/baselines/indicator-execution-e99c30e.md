# Indicator execution baseline — `e99c30e1`

This is the Phase-0 baseline for the `relational_rollup.mean` execution class.
It measures `local_walkability` through the production `IndicatorWorker` on a
set-based synthetic Melbourne footprint: 1,380,000 sample points grouped into
13,000 grid cells. Three fresh subprocess/database-clone trials ran against the
same immutable fixture definition.

## Result

| Metric | Baseline |
|---|---:|
| Median end-to-end | 7.676 s |
| p95 end-to-end | 7.701 s |
| Worst end-to-end | 7.704 s |
| Median incremental peak RSS | 1.988 GB |
| Worst incremental peak RSS | 2.008 GB |
| Resolve inputs | 4.996 s |
| Audit fingerprint | 2.196 s |
| Kernel | 0.022 s |
| Persist results | 0.048 s |
| DuckDB execution | 4.503 s |
| SQL statements | 29 |

The kernel and columnar persistence are already fast. Input resolution plus
audit fingerprinting account for approximately 94% of end-to-end time, and
the worker allocates approximately 2 GB while processing a calculation whose
output contains only 13,000 numeric rows. This quantitatively confirms that the
next phase must eliminate input-cardinality Python lineage materialization; a
kernel-specific patch would target the wrong component.

The worker independently recomputed the SQL mean and compared every output
feature, structural field, quality flag, and numeric value at `rtol=1e-12`,
`atol=1e-12`. Parallel DuckDB averages are not guaranteed to be bitwise stable,
so certification uses numerical tolerance rather than an invalid exact-float
digest.

Machine-readable measurements are in
[`indicator-execution-e99c30e.json`](indicator-execution-e99c30e.json).

## Environment

- macOS 15.6.1, arm64
- 16 logical CPUs; DuckDB configured for 8 threads
- 64 GiB physical memory
- DuckDB 1.5.5
- Reference commit `e99c30e1eefb9ab7a2fb63bc99f3e44eab033cf5`
