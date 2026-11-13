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
parameters_fields: [apply_osmnx_simplify, builder_backend, component_min_nodes, connection_threshold, edge_intersection_truncation, fallback_to_legacy_on_compatibility_error, feature_type_id, legacy_fold, profile, region_record_ref, retain_all, target_crs]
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

The `columnar_v1` path performs one bounded DuckDB PBF scan, sparse
component selection, compiled graph-free simplification, truncation, street
counts, projection, and direct GeoParquet publication. It is the certified
default. The reference OSMnx/XML path remains selectable for rollback. The PBF
owns source identity, snapshot provenance, and offline reproducibility. Neither
path queries Overpass.

The graph is stored as GeoArrow-encoded GeoParquet (`nodes.parquet` and
`edges.parquet`) plus `meta.json`. A single curated `network` feature points to
these canonical compact artifacts. Consumers that still require NetworkX
reconstruct it losslessly and lazily with `graph_from_gdfs`; construction and
table-native consumers never allocate it.

The prepared network is shared across projects through the immutable artifact
cache. Its key contains the prepared-PBF content hash, normalized final and
guarded geometry hashes, profile declaration/version, topology options, target
CRS, requested backend, builder/loader versions, and relevant runtime library
versions (including the table/geometry serialization stack). Project IDs,
feature IDs, and ingestion IDs are intentionally absent.
Legacy and columnar variants therefore coexist without collision, while two
projects with identical scientific inputs reuse one generation. Catalog-backed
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
| `target_crs` | `str \| null` | `null` | Resolver-selected metric CRS; inferred when omitted. |
| `apply_osmnx_simplify` | `bool` | `true` | Apply OSMnx topological simplification. |
| `builder_backend` | `legacy_osmnx_xml \| columnar_v1` | `columnar_v1` | Explicit construction backend. |
| `fallback_to_legacy_on_compatibility_error` | `bool` | `false` | Retry legacy only for classified missing-runtime compatibility failures. |
| `legacy_fold` | `LegacyFoldSpec \| null` | `null` | Build the network the way legacy GHSCI does: a directed OSMnx read folded into an undirected graph, then short dead ends dropped (`dangle_prune_m`). Resolver-owned from the methodology. Either builder builds it, to the same network: `legacy_osmnx_xml` (OSMnx and networkx, the oracle) or `columnar_v1` (the engine on arrays, with `fallback_to_legacy_on_compatibility_error` to hand OSMnx what the arrays cannot promise an equal result for). It takes any profile, simplification and component threshold (legacy's own network is the fold with the defaults) and refuses `component_min_nodes` and `edge_intersection_truncation`. Left out of the dump while unset. |

Source freshness belongs to the OSM PBF source, not to graph construction.
Fallback is never permitted for corrupt/incomplete data, empty topology,
projection/parity failure, or resource exhaustion. Manifests record requested and
used backends, fallback status, scientific identity, per-stage timings, RSS, and
spill bytes.

## The legacy fold (`legacy_fold`)

A methodology whose `network_construction` is `legacy_directed_fold` (`legacy_v4_16`)
asks for the network legacy GHSCI builds
(`_03_create_network_resources.py`). Correcting ghsci's own build cannot give it:
legacy reads the network as a directed OSMnx graph and folds it into an undirected
one with networkx's `to_undirected`, which keeps one edge per street in the
direction networkx last visited it, and sample points start at an edge's first
vertex, so that direction decides where they sit. The fold is therefore replayed,
not approximated, by `_build_osmnx_graph` with `legacy_fold` set:

1. the prepared PBF is extracted to XML as for the ordinary OSMnx build, and refused
   unless its selected elements are in type-then-id order (`osm_pbf_unsorted`): the
   fold's directions and keys follow the order elements are read in, as legacy's
   did on an Overpass response;
2. `graph_from_xml` reads it directed, keeping only the way kind and the direction
   tags (`highway`, `junction`, `oneway`), and the ordinary truncate, component,
   simplify, truncate, component and street-count steps follow;
3. `graph.to_undirected()`: opposite arcs on one key become one edge. networkx
   updates the attribute dict of the arc visited first with that of the arc visited
   last, so where both carry an attribute the last one wins, geometry and its
   direction included. `merged_distinct_ways` counts the pairs that came from
   different OSM ways: two streets become one edge, with attributes of mixed origin;
4. `prune_short_dangles(dangle_prune_m)`: one pass that drops edges shorter than the
   threshold (half the sample interval in legacy) with a degree-1 end, judged on the
   degrees before the pass, then the isolated nodes (a transcription of `_03:231-256`,
   tested against legacy's own function on random graphs);
5. `project_graph` returns one arc per street, written with a `highway` column (the
   sorted distinct way kinds joined by `|`; OSMnx's own list order follows the hash
   seed) and identified by `semantic_legacy_network_sha256`, a hash of the written
   tables that follows keys, the direction of every geometry and the way kind.

The artifact is read as symmetric (`profile_bidirectional` stays true): consumers
fold edges into unordered pairs and walk each edge from its geometry's first vertex.

Nothing is downloaded: this is OSMnx's graph code on the PBF ghsci already holds.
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

### A columnar engine for the fold (wired, off by default)

The fold takes about 250 s and 12.7 GiB on Greater London in the OSMnx build above; a
spike (`reports/benchmarks/legacy_fold_columnar_spike_20261027.md`) reproduced it bit for
bit on NumPy arrays and one numba kernel in 17 s and 5.1 GiB. The engine was built in
pieces behind the OSMnx build, which stays the oracle and the fallback, and is wired to
the loader behind a switch that is off by default (below). The pieces:

- `DuckDbOsmPbfNetworkReader.read_ways` returns the ways a profile selects and every
  node they reference as flat arrays (`RawWayTables`: ids ascending, coordinates to
  OSM's seven decimals, the two direction facts as booleans, the way kind as a code, the
  node references in each way's order). It cuts nothing to the area: the engine does.
  It builds the same `raw_osm` selection as `read`, so the selected ways are the same.
- The order of the elements in the file does not matter: ways and nodes come back in id
  order, which is the order of an Overpass response, the order the legacy build
  followed. A file that repeats an element id among the objects the network uses (two
  versions of one object) is refused with `osm_pbf_unsorted`, as the XML path refuses it.
- `spatial/columnar_fold.build_arcs` turns the arrays into the arcs of OSMnx's directed
  graph in the order OSMnx creates them, with the keys it gives them and the lengths it
  measures (a vector call over all arcs; a scalar call does not give the same bits).
  The tests compare it with `osmnx.graph._create_graph` on hand-built cases, on random
  ways and on Las Palmas, down to the adjacency order and the last bit of every length.
- The stages that follow, each a pure function from one `FoldGraph` to another and each
  tested against the OSMnx or networkx function it stands for: `truncate_to_polygon`
  (OSMnx's own membership function), `largest_component` and `keep_components`,
  `simplify` (OSMnx's `simplify_graph`, with its path walk as one numba kernel,
  `spatial/_fold_kernels.py`), `count_streets`, `fold` (`to_undirected`) and `prune`
  (legacy's `prune_short_dangles`). Two things in networkx cannot be reproduced from the
  arrays: a subgraph that keeps under half the nodes is listed in set order, and OSMnx
  can stop at an "impossible simplify pattern". Both raise `FoldUnsupported`, the signal
  to build the network with OSMnx instead.
  The tests also pin the rules that decide the result: the edge is reported from the
  earlier node and the arc whose tail is the later node wins its attributes, endpoints
  are judged again after the paths are replaced (a ring then goes), a new edge takes the
  next key of its pair, and a simplified length is a sum of `np.float64` in path order.
- `spatial/columnar_fold_build.build_columnar_fold` runs them in the order of
  `_build_osmnx_graph` and returns the two tables the artifact is written from (`nodes`:
  `osmid, x, y, street_count, geometry`; `edges`: `u, v, key, length, geometry, highway`),
  projected with one PROJ call over the nodes and one over the vertices of the simplified
  edges, with the fold's counts (`arcs_read`, `merged_distinct_ways`, `streets_folded`,
  `edges_pruned`, `nodes_pruned`) and per-stage seconds and sizes. Its tables hash to the
  same `legacy_network_sha256` as the OSMnx build's, and where nothing is left to build it
  fails with the code OSMnx's build gives (`osm_network_filter_empty` for no node or no
  matching way in the area, `osm_network_graph_empty` for the rest). A street-less result
  also fails with `osm_network_graph_empty`, where OSMnx's `project_graph` raises a bare
  `ValueError` the loader does not catch. A guarded or final component under half the
  nodes, and OSMnx's impossible pattern, raise `FoldUnsupported`: build with OSMnx.
  Measured against the OSMnx build: Las Palmas, Olomouc and Greater London equal in
  tables and counts; all 16 combinations of `simplify`, `retain_all`,
  `connection_threshold` and the prune equal on Las Palmas and on Olomouc; 40 random
  sub-regions of Las Palmas equal or failing with the same code. London takes 17 s and
  4.5 GiB against 250-290 s and 12 GiB.

How the loader uses it. `builder_backend=columnar_v1` with a `legacy_fold` builds the
fold with `build_columnar_fold` where `legacy_osmnx_xml` builds it with OSMnx; the
resolver picks between them from the deployment's `executor.legacy_fold_engine`
(`oracle`, the default, or `auto`), unless the project or the box names
`legacy_osmnx_xml`, which keeps OSMnx. `auto` also sets
`fallback_to_legacy_on_compatibility_error`: a `FoldUnsupported`
(`columnar_fold_set_order`, `columnar_fold_impossible_pattern`) is a compatibility
failure, and the loader builds that network with OSMnx and records
`network_builder_fallback_used` and the code. Any other failure stays a failure, with
the code OSMnx's build gives. The artifact is the same either way: the same
`semantic_legacy_network_sha256` and the same parquet bytes (`write_network_tables_parquet`
takes `highway=True` for the fold), the same counters in the `legacy_fold` block of the
manifest; what differs is `network_builder_backend_used`, `network_builder_version`
(`columnar-fold-v1`) and the cache key, whose `builder_versions` names the engine, so
going back to OSMnx reuses what OSMnx built and the two never stand in for each other.
The engine reads in id order whatever order the file holds, and refuses a repeated id.
`legacy_fold_engine=oracle` is the way back, for the fold alone.

## Extraction correctness and performance

The legacy `osm_network_extract.py` path uses three streaming passes over the
prepared PBF:

1. collect node IDs inside the guarded acquisition bbox;
2. select profile-matching ways touching any collected node and collect every
   node reference from those ways;
3. write all selected ways and every referenced node to OSM XML.

This matches complete-way Overpass selection semantics: a way intersecting the
area is retained whole, including endpoint nodes outside the bbox. Missing node
references are reported as a structured failure; they are never silently
dropped. Independent passes make element ordering irrelevant.

The sparse sets scale with the acquisition area. The network path does not use
libosmium's dense global-ID tracker, avoiding its roughly 1.5–2 GB fixed memory
cost. The consumer-complete AOI PBF is created once by `OsmLoader`, then reused
by QuackOSM and every network rebuild instead of rescanning the regional PBF.

Profiles in `network_profiles.py` are the single source of truth. Each has a
versioned predicate, directionality, and explicit useful node/way tags. The
equivalent Overpass filter is generated only for parity tooling.

The columnar path performs one `ST_ReadOSM` scan into a bounded temporary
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

1. parse the complete XML with `graph_from_xml(simplify=false, retain_all=true)`;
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

Both builders write the node table in `osmid` order and the edge table in
`(u, v, key)` order, and that order is part of the artifact: its bytes are
`artifact_sha256`, and a routing graph numbers its nodes by table row. The
searches renumber a copy of the graph for memory locality and map back
themselves; the artifact is never reordered for them
([24_INDICATOR_PERFORMANCE.md](../../24_INDICATOR_PERFORMANCE.md#node-order-of-the-routing-graph)).
`semantic_network_sha256` and `semantic_legacy_network_sha256` are defined row by
row and computed a chunk of rows at a time over the same bytes
([Network digests](../../24_INDICATOR_PERFORMANCE.md#network-digests)).

The OSMnx/NetworkX read adapter remains available for explicit legacy and
rollback tooling, but production consumers do not call it. The table-native
and graph-adapter paths are certified with canonical hashes over OSM node
identity, routing weights, edge geometry/orientation, and consolidated
intersection centroids.

The process-global OSMnx useful-tag settings are set explicitly under a lock and
restored in `finally`, so concurrent builds cannot leak profile state.
`consolidate_intersections(rebuild_graph=true)` is never used because it changes
routing topology; indicator code performs non-destructive intersection counting.

## Reproducibility and cache identity

The artifact fingerprint includes:

- the validated prepared PBF SHA-256 (with the raw SHA retained as lineage);
- input fingerprint and exact AOI WKB;
- all validated parameters and the full versioned profile;
- target CRS;
- extractor, loader, both builder, and installed OSMnx versions.

The full SHA-256 is used as the artifact directory name. Publication is staged
and atomically promoted. `force_refresh` rebuilds the same identity safely.
`meta.json` records raw and prepared PBF hashes, the prepared-asset contract,
PBF bounds/timestamp, profile/filter hashes, selected counts, OSMnx version, a
deterministic semantic identity, requested/used backend and fallback status,
artifact SHA, CRS, node/edge counts, stage timings, peak RSS, and spill bytes.

## Failures

The loader fails without publishing an artifact when:

- prepared metadata, bytes, checksum, raw lineage, or coverage is invalid;
- a source-passthrough PBF has unknown or insufficient header coverage;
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
  references, missing references, and an end-to-end PBF→OSMnx graph;
- prepared-asset tests cover durable reuse, checksum corruption, raw-source
  mismatch, missing contracts, and insufficient guarded coverage;
- a parity test feeds the exact selected elements through OSMnx's XML and
  Overpass-response parsers and requires identical nodes, keyed edges, and raw
  attributes;
- contract tests cover atomic persistence, cache reuse/invalidation, metadata,
  content hashes, and failed-build cleanup;
- `scripts/benchmark_network_readers.py` runs production XML and the JSON parity
  oracle in isolated subprocesses and records wall time, peak RSS, topology, and
  semantic hashes.
