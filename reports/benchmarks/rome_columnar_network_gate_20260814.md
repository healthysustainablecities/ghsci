# Rome columnar street-network Gate 0 — 2026-08-14

## Decision

**PASS.** Proceed to a feature-flagged production implementation of the
DuckDB columnar extractor plus compiled, graph-free simplifier. The disposable
prototype clears the correctness, latency, memory, no-XML, and reproducibility
gates on the frozen Rome fixture.

This report approves the architecture, not an immediate default-path cutover.
The production loader remains unchanged at Gate 0.

## Frozen fixture and oracle

- Prepared PBF: 50,631,000 bytes; 6,728,800 decoded OSM objects.
- Profile: `ghsci_pedestrian`.
- Region: the saved Rome Nominatim administrative polygon.
- Target CRS: `EPSG:32633`.
- Oracle: the production reference-complete XML passed through the current
  OSMnx 2.1.1 builder.
- Oracle result: 158,435 nodes and 452,352 directed edges.
- Conservative oracle runtime (starting from existing XML): 93.65 s.
- Conservative oracle peak RSS: 6,631 MiB.

The candidate starts from the PBF, so its timing includes the decode and
selection work that the conservative oracle timing excludes.

## Acceptance gates

| Gate | Required | Observed | Result |
|---|---:|---:|---|
| Scientific topology/content | Exact | Exact | Pass |
| Rome p50 wall time | <= 55 s | 4.71 s | Pass |
| Rome p95 wall time | <= 65 s | < 4.74 s | Pass |
| Peak RSS | <= 3 GiB | 2,691 MiB worst | Pass |
| XML intermediate | None | None | Pass |
| Fresh-process reproducibility | Stable | Stable hashes | Pass |

Five bounded-memory fresh-process wall times were 4.647, 4.631, 4.709,
4.712, and 4.733 seconds. Peak RSS values were 2,608, 2,691, 2,446, 2,525,
and 2,597 MiB. This is a conservative 19.9x p50 speedup over the normalized
oracle and a 2.46x reduction in worst-case memory.

## Correctness evidence

The candidate matches the oracle exactly for:

- all stage counts from guarded raw topology through final component;
- final node IDs and projected coordinates;
- all node `street_count` values (sum 452,823);
- the full edge multiset of directed endpoints, stored routing length, and WKB
  geometry (452,352 of 452,352 edges).

NetworkX's arbitrary integer `key` labels are permuted on 3,370 parallel-edge
records, while the complete unkeyed scientific content multiset is identical.
These keys only distinguish parallel rows and are not consumed as scientific
measurements. Production should define artifact identity over canonical edge
content rather than incidental insertion-order key labels.

Three fresh artifact runs were byte-identical:

- nodes SHA-256:
  `d02c5ab0a0fee9f425b2852855b2b4dda2c0e416247de01eded3fe8de4073e63`
- edges SHA-256:
  `c4db7b53d2df045d9e51c0513ac7fb3730836ff307039c9a31383ce4279aa4c9`

## Root causes and design conclusions

The existing cost is architectural, not primarily OSM download time. The
three-pass PBF-to-XML conversion, OSMnx/NetworkX object allocation, graph
component operations, and Python simplification dominate. Re-downloading with
OSMnx would add network latency and provider dependence without removing those
costs.

The successful prototype uses:

1. one DuckDB `ST_ReadOSM` scan with SQL way/reference selection;
2. exact guarded-polygon filtering before Python allocation;
3. minimal Arrow transfer (`id`, endpoints, coordinates only);
4. SciPy sparse weak-component selection;
5. pyrosm 0.13's compiled, graph-free OSMnx-compatible simplifier;
6. columnar final truncation, street counts, projection, and GeoParquet write;
7. a 768 MiB DuckDB cap with an isolated temporary spill directory.

A subtle parity requirement was discovered: direct decoded coordinates must be
normalized to OSM's canonical seven decimal places. Without normalization,
floating conversion differs by roughly 1e-15 degrees for 68 nodes digitized on
the administrative boundary, which changes the final largest component. The
normalization is deterministic and preserves OSM's native nanodegree precision.

## Revised deployment plan

### Phase 1 — production-grade columnar core

- Move candidate logic behind typed internal interfaces; keep DuckDB access in
  the repository's storage adapter boundary.
- Pin and license-review the compiled simplifier dependency and its binary
  wheels for supported platforms.
- Replace hard-coded fixture expectations with reusable semantic parity
  validators and canonical content hashing.
- Add synthetic tests for self-loops, parallel ways, rings, duplicate refs,
  disconnected components, boundary nodes, empty extracts, and corrupt PBFs.

Exit: unit/contract suites pass and no production default changes.

### Phase 2 — feature-flagged builder

- Add `legacy_osmnx_xml` and `columnar_v1` backends behind configuration.
- Preserve manifests, provenance, cancellation, bounded temp storage, and
  actionable failure codes.
- Emit per-stage latency, peak RSS, spill bytes, counts, and semantic hash.
- Retain automatic fallback only for explicitly classified compatibility
  failures; never silently hide parity failures.

Exit: both backends produce semantically identical Rome artifacts.

### Phase 3 — representative-city certification

- Run cold-cache, fresh-process comparisons across small, medium, large,
  coastal/multipolygon, high-latitude, and dense-parallel-edge cities.
- Require exact canonical scientific content, deterministic artifacts, >=2x
  p95 speedup, and memory within the worker envelope on every supported tier.
- Add adversarial fixtures for PBF ordering, missing references, malformed tags,
  and disk-spill exhaustion.

Exit: signed benchmark matrix and rollback drill.

### Phase 4 — cache and dual artifacts

- Key the global prepared-network cache by PBF content hash, profile version,
  guarded geometry hash, CRS, and builder version.
- Publish the compact columnar artifact as canonical; construct NetworkX only
  for legacy consumers that still require it.
- Keep writes atomic and immutable, with checksums and garbage-collection
  policy.

Exit: cache isolation, corruption, concurrency, and eviction tests pass.

### Phase 5 — consumer migration and operations

- Migrate routing, sampling, metrics, and visualization consumers to the
  smallest suitable representation.
- Enforce worker memory/time/temp-disk budgets and expose progress/cancellation.
- Add canary rollout, backend-level rollback, dashboards, alerts, capacity
  tests, runbooks, and disaster-recovery verification.

Exit: staged real-user deployment, then remove the XML path only after the
rollback window and compatibility telemetry are clean.

## Go/no-go risks before Phase 1

- pyrosm 0.13 is a new compiled dependency and must pass wheel availability,
  supply-chain, license, and supported-architecture review.
- Canonical identity must intentionally exclude incidental parallel-edge key
  numbering while retaining the entire scientific content multiset.
- The Rome result is strong but not sufficient for rollout; the representative
  city matrix remains a mandatory gate.
