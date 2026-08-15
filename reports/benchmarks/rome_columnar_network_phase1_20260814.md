# Rome columnar street-network Phase 1 — 2026-08-14

## Decision

**PASS.** The production-grade columnar construction core satisfies the Phase
1 correctness, performance, memory, determinism, dependency, and test gates.
It is not wired into the production loader and does not change the default
backend. Phase 2 remains an explicitly supervised, feature-flagged integration.

## Implementation boundary

- `OsmPbfNetworkReader` defines a typed, backend-neutral source port.
- `DuckDbOsmPbfNetworkReader` owns the single bounded-memory PBF scan and all
  DuckDB SQL.
- The spatial core performs sparse component selection, compiled graph-free
  simplification, exact region truncation, projection, canonical keying, and
  semantic hashing without constructing a NetworkX graph.
- The Parquet writer accepts canonical node/edge tables directly.
- `pyrosm==0.13.0` is pinned with hashes. It is MIT-licensed and publishes
  native wheels for the project's supported CPython platforms. Future upgrades
  require the same parity gate.

## Frozen Rome certification

The candidate starts from the 50,631,000-byte prepared Rome PBF and uses the
saved administrative polygon, the `ghsci_pedestrian` profile, and
`EPSG:32633`. The OSMnx 2.1.1 oracle contains 158,435 nodes and 452,352
directed edges and takes 93.65 seconds from its existing XML intermediate.

Five fresh-process production-core runs produced:

| Run | Wall time (s) | Peak RSS (MiB) | Gate |
|---:|---:|---:|:---:|
| 1 | 6.359 | 2,829.4 | Pass |
| 2 | 6.383 | 2,864.7 | Pass |
| 3 | 6.471 | 2,815.5 | Pass |
| 4 | 6.585 | 2,864.1 | Pass |
| 5 | 6.437 | 2,862.6 | Pass |

Median wall time is 6.437 seconds, worst wall time is 6.585 seconds, and
worst peak RSS is 2,864.7 MiB. This is a conservative 14.5x median speedup over
the oracle while remaining below the 3 GiB worker limit. Every run produced
semantic SHA-256
`283240742ddf780c63fc57920bcd00ae9a46c4364219c2df6b2d2709a4dab703`.

## Exact scientific equivalence

A fresh candidate artifact was compared directly with the frozen oracle:

- node IDs: exact;
- projected node coordinates: exact;
- physical `street_count`: exact;
- complete unkeyed multiset of `(u, v, length, geometry WKB)`: exact for all
  452,352 directed edges;
- all guarded-raw, component, simplified, truncated, and final stage counts:
  exact.

Canonical identity intentionally excludes arbitrary parallel-edge key labels
while retaining every scientific edge value and multiplicity.

## Adversarial and operational evidence

Tests cover explicit and reverse one-way streets, implicit roundabout
direction, reciprocal geometry orientation, physical street counts, rings,
parallel edges, duplicate references, missing references, disconnected components,
component thresholds, simplification, endpoint integrity, unsafe tag keys,
coordinate normalization, deterministic writes, and semantic hashing.

- Complete unit suite: 1,981 passed.
- Targeted Ruff checks: passed.
- Strict targeted mypy: passed.
- No XML intermediate is produced.
- DuckDB is capped at 768 MiB and uses an isolated temporary spill directory.
- The production loader selection and default remain unchanged.

## Remaining rollout gates

Phase 2 must add an explicit `columnar_v1` feature flag, telemetry, provenance,
cancellation, classified failures, and a deliberately narrow compatibility
fallback. Phase 3 must certify a representative city matrix before any default
cutover. The 3 GiB Rome margin is adequate for this phase but intentionally
treated as a rollout constraint, not proof for larger or denser cities.
