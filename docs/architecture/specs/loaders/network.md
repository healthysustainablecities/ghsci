---
loader_class: NetworkLoader
module: ghsci.loaders.builtins.network
integration_role: network
provider: derived
standardized_contract: network_v1
transformation_steps: [derive]
upstream_loaders: [osm, region]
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
| `legacy_fold` | `LegacyFoldSpec \| null` | `null` | Build the network the way legacy GHSCI does: a directed OSMnx read folded into an undirected graph, then short dead ends dropped (`dangle_prune_m`). Resolver-owned from the methodology; requires `builder_backend=legacy_osmnx_xml`, `profile=ghsci_pedestrian`, `apply_osmnx_simplify=true` and no `connection_threshold`. Left out of the dump while unset. |

Source freshness belongs to the OSM PBF source, not to graph construction.
Fallback is never permitted for corrupt/incomplete data, empty topology,
projection/parity failure, or resource exhaustion. Manifests record requested and
used backends, fallback status, scientific identity, per-stage timings, RSS, and
spill bytes.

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
