# Server-edition performance certification — first run

**Date:** 2026-08-28 · **Scale:** melbourne (13,000 grid cells / 1,380,000 sample
points) · **Trials:** 5 per class, 1 warmup, fresh subprocess per trial ·
**Machine:** local dev (Apple Silicon), PostgreSQL 17.10 + PostGIS 3.5.6 on a
local socketless TCP cluster; DuckDB embedded in-process.

This closes ADR 0007 invariant 5's open item: the server edition now has its
own certification harness (`tests/perf/certify_indicator_execution.py
--backend postgres`), its own CI gate (`indicator-perf-postgres`, HEAD vs
merge-base on one runner), and this first recorded run. Numbers below are
medians of 5.

## Results

| Execution class | Indicator | DuckDB wall | Postgres wall | ratio | DuckDB peak RSS | Postgres client peak RSS |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `relational_rollup.mean` (1.38 M rows in) | `local_walkability` | 0.136 s | 0.943 s | 6.9× | 288.7 MB | 25.3 MB |
| `relational_rollup.weighted_mean` | `pop_walkability` | 0.057 s | 0.104 s | 1.8× | 191.9 MB | 0.2 MB |

Absolute deployment budgets (p95 wall ≤ 5 s, incremental RSS ≤ 1 GB,
fingerprint ≤ 0.25 s): **both editions pass with an order of magnitude of
headroom.** The fingerprint phase is ~30 µs on both — the generation-token
fast path works identically through the Postgres adapter.

## Cross-edition result identity

The seeders derive identical ids in both engines (`md5(...)::uuid` and `uuid5`
agree byte-for-byte), so the canonical snapshots are directly comparable:

- `canonical_structure_sha256` **equal** across editions for both classes;
- all 13,000 mean values and all regional weighted means **numerically
  identical at 1e-12** between editions.

That is invariant 1 (same numbers) demonstrated at city scale through two
entirely different storage engines, on the same run that measures invariant 5.

## Reading the ratio honestly

The 6.9× mean-class gap is an embedded columnar engine against a
client-server row store reached over TCP — the expected class difference, not
an adapter defect: the Postgres run spends its time in one server-side
aggregate over 1.38 M rows plus a 13,000-row result persist, and its absolute
cost (0.94 s) is well inside the 5 s deployment budget. The certification
exists so this characteristic is **pinned**: each edition gates against its
own merge-base measurement (`compare` refuses a cross-edition comparison
outright — `backend` and `fixture_identity` both mismatch), so the server
edition can neither silently rot against itself nor be graded on the embedded
edition's clock.

## What RSS means per edition

DuckDB's figure includes the query engine — the joins and aggregations happen
inside the measured process. The Postgres figure is the **client** (worker,
kernels, adapter): the relational work happens in the server, whose memory is
a server budget (`work_mem`), not an artifact of this repository's Python.
The wall gate covers both sides; the memory gate covers the side a code
change here can regress. This asymmetry is by construction and recorded in
`tests/perf/_certify_postgres.py`.

## Reproduce

```bash
GHSCI_TEST_POSTGRES_DSN=postgresql://... \
  make test-perf-certify CERT_BACKEND=postgres CERT_SCALE=melbourne \
  CERT_TRIALS=5 CERT_SLUG=local_walkability \
  CERT_OUTPUT=reports/certification/pg-mean.json
```

Same-commit self-comparison in regression mode passes (verified on this run);
a duckdb-vs-postgres comparison is refused (verified on this run).
