# Phase 3 — representative network certification

Date: 2026-08-14

Decision: **NO-GO for default cutover**

Legacy default: **unchanged**

## Outcome

The columnar builder passed every gate that could be exercised with the
SHA-pinned local fixtures. All four registered profiles produced exactly the
same persisted scientific hash as the deployed OSMnx oracle. Candidate parquet
bytes were deterministic across five fresh processes per fixture. Every
performance, peak-RSS, and spill-volume gate passed.

Default cutover remains blocked because the approved matrix requires a real,
SHA-pinned high-latitude city and no such local fixture is available. The
synthetic Tromsø-like adversarial regression passes, but it is deliberately not
accepted as a substitute for the real-city gate.

## Results

| Fixture | Profile | Nodes / edges | Legacy p95 | Columnar p95 | Speedup | Candidate peak RSS | Spill | Parity |
|---|---|---:|---:|---:|---:|---:|---:|---|
| Las Palmas | `ghsci_pedestrian` | 11,974 / 34,234 | 6.820 s | 0.728 s | 9.36× | 625.5 MiB | 0 | exact |
| Las Palmas | `walking` | 11,630 / 32,912 | 6.998 s | 0.733 s | 9.54× | 608.6 MiB | 0 | exact |
| Las Palmas | `cycling` | 8,915 / 18,346 | 5.604 s | 0.677 s | 8.27× | 591.4 MiB | 0 | exact |
| Las Palmas | `driving` | 5,167 / 9,907 | 3.912 s | 0.585 s | 6.69× | 511.5 MiB | 0 | exact |
| Turin | `ghsci_pedestrian` | 35,619 / 109,658 | 19.203 s | 1.443 s | 13.31× | 1,017.9 MiB | 0 | exact |
| Rome | `ghsci_pedestrian` | 158,435 / 452,352 | 105.581 s | 6.941 s | 15.21× | 2.844 GiB | 478.1 MiB | exact |

Rome stayed below the 3 GiB candidate gate, but only by about 160 MiB. That is
a valid pass, not a comfortable production margin; the deployment phase must
retain resource admission, spill telemetry, and a fail-safe fallback policy.
The Rome legacy oracle peaked at 6.436 GiB.

## Defects found and closed

The first four-profile run exposed exact-parity failures for cycling and
driving even though topology, projected nodes, and the complete edge multiset
matched. The remaining differences were 52 and 38 node `street_count` values.
The cause was operation order: deployed OSMnx calculates this attribute on the
simplified guarded graph, whereas the candidate retained raw-graph counts.

The core now recomputes street counts after guarded simplification and before
final-region truncation. It also reproduces OSMnx's observable handling of
directional parallel edges and keyless self-loop de-duplication. Real Las
Palmas cycling and driving hashes then matched exactly. Regression coverage
includes direction reversal, implicit roundabouts, rings, parallel ways,
high-latitude projection, element ordering, invalid profile regexes, incomplete
references, corrupt PBFs, and spill-capacity admission.

## Evidence integrity

- 48 fresh subprocesses: three legacy plus five columnar runs for each of six
  fixture/profile combinations.
- PBF and region inputs are SHA-256 pinned before execution.
- Reused results are accepted only when backend, implementation fingerprint,
  and both parquet checksums match.
- Candidate artifact checksums are identical across all five runs.
- The report is content-addressed after all gate decisions are present.
- OS page cache was uncontrolled and is recorded as such; no cold-cache claim
  is made.

Evidence SHA-256:
`0a92557cb75bea73394dc4041d46e0c44f3a7f83f8eac07092736b76d6c7bd47`

Implementation SHA-256:
`9829e011fcda8a538bfd2a5b26bce99f16cba7ae068894d002370282008ddfd0`

The compact committed evidence is
`reports/benchmarks/network_columnar_certification_phase3_20260814.json`.
The full run directory was generated at
`/tmp/ghsci-network-certification-20260814-v2`.

## Required next gate

Supply a local real high-latitude PBF plus region polygon and their expected
SHA-256 values, then add the fixture to the matrix and rerun this certification.
Only a complete passing matrix may authorize changing the production default.
