# Indicator execution certification — Phase 2 weighted rollup

Phase 2 certifies the shared `relational_rollup.weighted_mean` class used by all
thirteen population-weighted regional indicators. The representative
`pop_walkability` run consumes 13,000 grid-cell values, population observations,
coverage multipliers, and grid-to-region containment from the immutable
Melbourne fixture.

The previous operator built the full participating join twice: once to find an
invalid-weight witness and once to aggregate. The candidate performs one grouped
query that returns both each weighted mean and a deterministic invalid-row
witness. Shared Python validators still produce the canonical domain errors.

## Result

| Metric | Baseline | Candidate | Improvement |
|---|---:|---:|---:|
| Median end-to-end | 64.7 ms | 48.9 ms | 24.5% lower |
| p95 end-to-end | 66.4 ms | 50.1 ms | 24.6% lower |
| Median incremental peak RSS | 45.2 MB | 35.2 MB | 22.1% lower |
| Resolve inputs | 32.7 ms | 16.9 ms | 48.2% lower |
| DuckDB execution | 61.5 ms | 45.8 ms | 25.6% lower |
| SQL statements | 37 | 36 | one city-scale join removed |

Five baseline and seven candidate trials ran in fresh subprocesses and database
clones. Structural output matched exactly and the weighted value matched at
`rtol=1e-12`, `atol=1e-12`. Missing, negative, non-finite, and zero population;
missing or invalid multipliers; null indicator values; and SQL/Python-path parity
remain covered by the aggregate contract suite.

Machine-readable measurements are in
[`indicator-execution-phase2-weighted-rollup.json`](indicator-execution-phase2-weighted-rollup.json).
