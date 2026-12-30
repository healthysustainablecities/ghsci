---
loader_class: NetworkLoader
module: ghsci.loaders.builtins.network
integration_role: network
provider: derived
standardized_contract: network_v1
transformation_steps: [derive]
upstream_loaders: [osm, region]
optional_upstream_loaders: []
produces_feature_types: [network]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: NetworkLoaderParams
parameters_fields: [apply_osmnx_simplify, connection_threshold, feature_type_id, legacy_fold, profile, region_record_ref, retain_all, target_crs]
expectation_set: NetworkExpectations
expectation_fields: [expected_min_edges, expected_min_features, expected_min_nodes, expected_min_observations, expected_min_relationships]
---

# NetworkLoader specification

## Purpose and architecture

`NetworkLoader` builds GHSCI's routable graph from the validated prepared PBF
published by `OsmLoader`. The default path is:

```text
uploaded or auto-downloaded PBF
  → durable consumer-complete AOI PBF + typed manifest
  → checksum and coverage validation
  → bounded DuckDB profile extraction
  → graph-free simplification with OSMnx-compatible semantics
  → GeoParquet nodes + edges
```

The build performs one bounded DuckDB PBF scan, sparse
component selection, compiled graph-free simplification, truncation, street
counts, projection, and direct GeoParquet publication. The PBF owns source
identity, snapshot provenance, and offline reproducibility. Overpass is never queried.

The graph is stored as GeoArrow-encoded GeoParquet (`nodes.parquet` and
`edges.parquet`) plus `meta.json`. A single curated `network` feature points to
these canonical compact artifacts. Neither the build nor the consumers
allocate a graph object of OSMnx or NetworkX.

The prepared network is shared across projects through the immutable artifact
cache. Its key contains the prepared-PBF content hash, normalized final and
guarded geometry hashes, profile declaration/version, topology options, target
CRS, builder/loader versions, and relevant runtime library
versions (including the table/geometry serialization stack). Project IDs,
feature IDs, and ingestion IDs are intentionally absent.
Two projects with identical scientific inputs reuse one generation. Catalog-backed
hits validate the generation manifest and member sizes/checksums; corruption
publishes a repaired immutable generation. The standard lease-safe shared-cache
garbage collector and LRU budget policy own retirement and eviction.

## Inputs

- `region`: supplies the final analysis polygon.
- `osm`: supplies both raw-source lineage and a typed `prepared_osm` descriptor
  through its standardized-asset metadata. Large sources are reduced once to a
  consumer-complete AOI PBF; small or already-clipped sources use their durable
  raw landing directly. Uploaded and auto-downloaded inputs follow this same
  contract.

For automatic extract selection, `OsmLoader.resolve_runtime_params` expands the
acquisition bbox by the OSMnx 500 m guard before choosing/downloading an extract.
Raw passthrough PBFs must declare header bounds containing the same guarded
area. For extracted PBFs, the atomically committed manifest's exact requested
bounds are authoritative because the extraction writer may not retain a useful
`HeaderBBox`.
The loader fails closed when the manifest, checksum, raw lineage, or coverage
is absent, malformed, or insufficient.

## Parameters

`NetworkLoaderParams` is frozen and uses `extra="forbid"`.

| Field | Type | Default | Semantics |
|---|---|---:|---|
| `feature_type_id` | `str` | required | Resolver-owned feature type ID for the sentinel. |
| `region_record_ref` | `str` | `project_region` | Region feature used for final graph truncation. |
| `profile` | `ghsci_pedestrian \| walking \| cycling \| driving` | `ghsci_pedestrian` | Versioned tag and direction profile. |
| `retain_all` | `bool` | `false` | Keep every weak component; otherwise keep the largest. |
| `connection_threshold` | `PositiveInt \| null` | `null` | Remove weak components smaller than this many nodes. |
| `target_crs` | `str \| null` | `null` | The project's metric CRS; `null` reads the run's from the region (`metric_crs`). |
| `apply_osmnx_simplify` | `bool` | `true` | Apply OSMnx topological simplification. |
| `legacy_fold` | `LegacyFoldSpec \| null` | `null` | Build the network the way legacy GHSCI does: a directed read folded into an undirected graph, then short dead ends dropped (`dangle_prune_m`). Resolver-owned from the methodology. It takes any profile, simplification and component threshold (legacy's own network is the fold with the defaults). Left out of the dump while unset. |

Source freshness belongs to the OSM PBF source, not to graph construction.
Corrupt or incomplete data, empty topology, a projection failure and resource
exhaustion all fail the build. Manifests record the scientific identity, per-stage
counts and timings, RSS, and spill bytes.

## The legacy fold (`legacy_fold`)

A methodology whose `network_construction` is `legacy_directed_fold` (`legacy_v4_16`)
asks for the network legacy GHSCI builds
(`_03_create_network_resources.py`). Correcting ghsci's own build cannot give it:
legacy reads the network as a directed OSMnx graph and folds it into an undirected
one with networkx's `to_undirected`, which keeps one edge per street in the
direction networkx last visited it, and sample points start at an edge's first
vertex, so that direction decides where they sit. The fold is therefore replayed, not
approximated, on arrays (`spatial/columnar_fold_build.py`):

1. the ways the profile selects and their nodes are read in id order, the order of the
   Overpass response legacy's directions and keys followed. A file that repeats an
   element id is refused (`osm_pbf_unsorted`);
2. the directed arcs OSMnx would create are built, keeping only the way kind and the
   direction tags (`highway`, `junction`, `oneway`), and the ordinary truncate,
   component, simplify, street-count, truncate and component steps follow;
3. opposite arcs on one key become one edge, as in networkx's `to_undirected`: where
   both carry an attribute the arc visited last wins, geometry and its direction
   included. `merged_distinct_ways` counts the pairs that came from different OSM ways:
   two streets become one edge, with attributes of mixed origin;
4. the dead-end prune (`dangle_prune_m`): one pass that drops edges shorter than the
   threshold (half the sample interval in legacy) with a degree-1 end, judged on the
   degrees before the pass, then the isolated nodes (legacy's `prune_short_dangles`,
   `_03:231-256`);
5. the result is projected with one edge per street, written with a `highway` column
   (the sorted distinct way kinds joined by `|`) and identified by
   `semantic_legacy_network_sha256`, a hash of the written tables that follows keys, the
   direction of every geometry and the way kind.

The artifact is read as symmetric (`profile_bidirectional` stays true): consumers
fold edges into unordered pairs and walk each edge from its geometry's first vertex.

Nothing is downloaded: the build reads the PBF ghsci already holds. An uploaded PBF used
as it is has to declare header bounds that cover the guarded area.
`meta.json` and the sentinel carry a `legacy_fold` block: the request (`version`,
`dangle_prune_m`), counts of what the build did (`arcs_read`, `merged_distinct_ways`,
`streets_folded`, `edges_pruned`, `nodes_pruned`) and `single_overpass_request`. It has
no timings, so an identical network reads as an identical sentinel. Legacy fetched a
region from Overpass in one request only when its 500 m guard polygon was within
OSMnx's `max_query_area_size` (2,500 km2 of projected area, or of the convex hull for a
multi-part polygon); otherwise it merged several responses in an order a PBF cannot
reproduce, so `single_overpass_request` is false, a warning is logged, and the
directions and keys may differ from legacy's. A prune that leaves no street fails the
build with `osm_network_graph_empty`.

Las Palmas 2025, from the PBF ghsci held: 27,644 arcs, 17,775 streets after the fold
(50 pairs of different ways merged), 410 dead ends dropped, 17,365 edges and 11,979
nodes. Against legacy's tables the node ids, street counts, `(u, v, key)` with the ends
in legacy's order, geometry direction and vertices, lengths, `highway` and all 26,743
origins (walked from the first vertex) agree, within 1e-8 m for coordinates. That
comparison is the parity workspace's `harness/s1_3b_network.py`; the unit tests pin the
semantics on small networks and a golden master on the bundled 2023 extract.

### How the fold is built and what holds it to legacy

- `DuckDbOsmPbfNetworkReader.read_ways` returns the ways a profile selects and every
  node they reference as flat arrays (`RawWayTables`: ids ascending, coordinates to
  OSM's seven decimals, the two direction facts as booleans, the way kind as a code, the
  node references in each way's order). It cuts nothing to the area: the engine does.
- `spatial/columnar_fold.py` holds the stages, each a pure function from one `FoldGraph`
  to another: `build_arcs`, `truncate_to_polygon` (OSMnx's own membership function),
  `largest_component` and `keep_components`, `simplify` (its path walk is one numba
  kernel, `spatial/_fold_kernels.py`), `count_streets`, `fold` and `prune`.
- `spatial/columnar_fold_build.build_columnar_fold` runs them in order and returns the
  two tables the artifact is written from (`nodes`: `osmid, x, y, street_count,
  geometry`; `edges`: `u, v, key, length, geometry, highway`), with the fold's counts and
  per-stage seconds and sizes. Where nothing is left to build it fails with
  `osm_network_filter_empty` (no node or no matching way in the area) or
  `osm_network_graph_empty`.

OSMnx and networkx are the reference, and run in the tests only
(`tests/_support/osmnx_reference.py`). Each stage is compared with the library function
it stands for, and the whole build with OSMnx's, on awkward hand-built networks, on
random ones and on Las Palmas: the same ids, keys, directions, lengths to the last bit
and counts, hence the same `semantic_legacy_network_sha256` and the same parquet bytes.
Before OSMnx's build was removed from the application the two were also compared on eight
whole cities (Las Palmas, Olomouc, Wellington, Tallinn, Santo Domingo, Copenhagen,
Djibouti and Greater London): identical files and identical indicators, in 16 s against
228 s for London.

One rule is ghsci's own. When a component step keeps under half the nodes (an area of
islands), networkx lists the nodes it keeps in the order of a Python set, so the end some
streets are stored from is an accident of that set. The fold keeps the nodes' own order
there: the same streets and nodes, with a stored direction that can differ from what an
OSMnx run would give.

## Extraction correctness and performance

A way that uses any node inside the guarded acquisition bbox is retained whole,
including endpoint nodes outside the bbox, which is Overpass' complete-way selection.
Missing node references are reported as a structured failure; they are never silently
dropped. The consumer-complete AOI PBF is created once by `OsmLoader`, then reused by
QuackOSM and every network rebuild instead of rescanning the regional PBF.

Profiles in `network_profiles.py` are the single source of truth. Each has a
versioned predicate, directionality, and explicit useful node/way tags. The
equivalent Overpass filter is generated only for parity tooling.

The build performs one `ST_ReadOSM` scan into a bounded temporary
DuckDB, validates complete references, and transfers only minimal topology to
Python. It spills only into an isolated per-build directory that is removed
after the build.

The DuckDB working set is bounded per host rather than by a fixed number:
128 MiB per core, floored at 768 MiB and capped at 4 GiB, with threads bounded
in turn so each holds at least 64 MiB of that budget. DuckDB partitions hash
joins and window operators per thread, so the unspillable share of a query
grows with the core count, and a fixed cap that suits a small box runs out of
memory on a large one — a metro-scale AOI that completed on 16 threads under
the former fixed 768 MiB failed on 32 and again on 64. The ceiling stays far
inside `executor.worker_memory_limit_bytes`, which is the budget being spent.

Insertion order is not preserved. Every result the reader returns carries an
explicit total `ORDER BY` (`id`; `source_order, position`), so nothing depends
on scan order, and preserving it is what makes the large intermediates
unspillable.

## OSMnx operation order

The builder mirrors `graph_from_polygon` semantics:

1. read every selected way whole, with its nodes;
2. truncate to the polygon buffered by 500 m;
3. optionally retain only the largest weak component;
4. simplify while the guard is still present;
5. truncate to the final analysis polygon;
6. optionally retain the largest component;
7. apply the optional component-size threshold;
8. derive `street_count` from the guarded graph for final nodes;
9. project to the metric CRS.

## Consumer representation

`nodes.parquet` and `edges.parquet` are the canonical `network_v1` consumer
contract. Sampling walks edge rows directly. Accessibility and intersection
metrics construct only their smallest required native structures: rustworkx
for routing, SciPy KDTree for nearest nodes, and Shapely STRtree for nearest
edges. Node Point geometry is not materialized because canonical `x`/`y`
columns contain the same coordinates.

The node table is written in `osmid` order and the edge table in
`(u, v, key)` order, and that order is part of the artifact: its bytes are
`artifact_sha256`, and a routing graph numbers its nodes by table row. The
searches renumber a copy of the graph for memory locality and map back
themselves; the artifact is never reordered for them
([24_INDICATOR_PERFORMANCE.md](../../24_INDICATOR_PERFORMANCE.md#node-order-of-the-routing-graph)).
`semantic_network_sha256` and `semantic_legacy_network_sha256` are defined row by
row and computed a chunk of rows at a time over the same bytes
([Network digests](../../24_INDICATOR_PERFORMANCE.md#network-digests)).

`consolidate_intersections(rebuild_graph=true)` is never used because it changes
routing topology; indicator code performs non-destructive intersection counting.

## Reproducibility and cache identity

The artifact fingerprint includes:

- the validated prepared PBF SHA-256 (with the raw SHA retained as lineage);
- input fingerprint and exact AOI WKB;
- all validated parameters and the full versioned profile;
- target CRS;
- loader and builder versions, and those of the libraries the build uses.

The full SHA-256 is used as the artifact directory name. Publication is staged
and atomically promoted. `force_refresh` rebuilds the same identity safely.
`meta.json` records raw and prepared PBF hashes, the prepared-asset contract,
PBF bounds/timestamp, profile/filter hashes, selected counts, OSMnx version, a
deterministic semantic identity,
artifact SHA, CRS, node/edge counts, stage timings, peak RSS, and spill bytes.

## Failures

The loader fails without publishing an artifact when:

- prepared metadata, bytes, checksum, raw lineage, or coverage is invalid;
- the legacy fold is asked for and a source-passthrough PBF has unknown or
  insufficient header coverage;
- no nodes or matching ways exist in the area;
- any selected way references a missing node;
- truncation or a component threshold produces an empty graph;
- the graph fails configured node/edge expectations;
- the raw asset, region, artifact root, or file is missing.

Extraction/build failures carry stable error codes in
`ExpectationSuiteFailed.context`. Cache staging cleanup ensures a failed build
cannot leave a publishable partial graph.

## Verification gates

- filter unit tests cover every profile and rejected legacy keys;
- extraction tests cover PBF header bounds, insufficient coverage, boundary
  references, missing references;
- prepared-asset tests cover durable reuse, checksum corruption, raw-source
  mismatch, missing contracts, and insufficient guarded coverage;
- a parity test feeds the exact selected elements through OSMnx's XML and
  Overpass-response parsers and requires identical nodes, keyed edges, and raw
  attributes;
- contract tests cover atomic persistence, cache reuse/invalidation, metadata,
  content hashes, and failed-build cleanup.
