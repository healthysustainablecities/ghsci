# Rome columnar street-network Phase 5A — table-native consumers

Date: 2026-08-15

Decision: **PASS — production consumers no longer require NetworkX**

## Scope

This is the consumer-migration slice of Phase 5. Sampling now walks canonical
edge rows directly. Accessibility routing and density/covariate preparation
build rustworkx, KDTree, STRtree, and geometric intersection clusters directly
from `network_v1` node/edge tables. The OSMnx/NetworkX reader remains available
only as a compatibility and rollback adapter.

Operational budget enforcement, canary controls, alerting, capacity envelopes,
runbooks, and disaster-recovery drills remain Phase 5B. They are intentionally
not mixed with the scientific consumer cutover.

## Pre-implementation significance gate

Rome artifact:

- 176,539 nodes;
- 497,532 directed artifact edges;
- 244,666 folded undirected routing edges;
- 495,602 non-loop edge-index entries.

Fresh-process artifact initialization measured:

| Representation | Seconds | Incremental RSS |
|---|---:|---:|
| GeoParquet → OSMnx/NetworkX | 2.55–2.66 | 1,131.5 MiB |
| Canonical tables | 0.18 | 499.8 MiB |

The proposed path therefore cleared the implementation gate at approximately
14× faster artifact materialization and 56% lower retained memory.

Complete routing preparation (artifact read + rustworkx + KDTree + edge
STRtree) measured 6.36 seconds / 1,255 MiB incremental RSS through the graph
adapter and 4.64 seconds / 763 MiB table-native: 1.37× faster and 39% lower
retained memory.

## Scientific certification

`scripts/certify_network_consumers.py` runs both paths in isolated fresh
processes and compares canonical SHA-256 identities over:

- OSM node IDs and coordinates;
- undirected endpoint identities and routing weights;
- directed edge endpoint orientation, geometry, and geometric length;
- 12 m consolidated-intersection centroid coordinates.

Rome passed all four hashes exactly. Both paths produced 56,333 consolidated
intersections. Including that memory-intensive geometric consolidation, the
graph path took 23.63 seconds with 3,825 MiB maximum RSS; table-native took
19.07 seconds with 3,191 MiB maximum RSS. This is 1.24× faster and removes
about 634 MiB (16.6%) from peak worker memory while preserving exact scientific
content.

## Implementation safeguards

- Bounded content-addressed table cache with serialized cold reads.
- Node Point geometry is not materialized; canonical `x`/`y` is authoritative.
- Edge CRS is compared semantically through `pyproj.CRS`, not string spelling.
- Pre-`network_v1` compatibility artifacts without `street_count` preserve the
  old OSMnx behavior; production artifacts always store the field.
- Every accessibility producer receives a private rustworkx copy while sharing
  read-only tables, KDTree, edge index, and sample snaps.
- Cross-representation parity tests cover routing, coordinates, edge indexing,
  and intersection clustering.

## Verification gate

- Rome fresh-process canonical certification: PASS.
- Focused network/sampling/accessibility/covariate unit suite: 112 passed.
- Network loader/runner contract and loader unit suite: 47 passed.
- Focused affected unit/contract suite: 159 passed.
- Complete unit suite: 2,014 passed (five existing dependency deprecation
  warnings).
- Complete contract suite: 701 passed (one existing Starlette dependency
  deprecation warning).
- Targeted Ruff, Ruff formatting, and strict mypy: passed.
