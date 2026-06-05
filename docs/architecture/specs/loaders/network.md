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
parameters_fields:
  [apply_osmnx_simplify, connection_threshold, edge_filter_overrides, feature_type_id, intersection_tolerance_m, overpass_date, overpass_filter_override, pbf_reader, profile, region_record_ref, retain_all, target_crs]
expectation_set: NetworkExpectations
expectation_fields:
  [expected_min_edges, expected_min_features, expected_min_nodes, expected_min_observations, expected_min_relationships, suite_failure_threshold]
---

# NetworkLoader specification

## 1. Purpose

`NetworkLoader` is the **derived street-network loader**: it builds a
routable pedestrian network from OsmLoader's already-fetched raw PBF,
persists it as two **GeoArrow-encoded GeoParquet** files (`nodes.parquet`,
`edges.parquet`) — portable, DuckDB/QGIS-inspectable, version-safe (replacing
the prior opaque pickled NetworkX blob) — and emits a single sentinel
`network` feature carrying the artifact references (`nodes_path`/`edges_path`/
`artifact_sha256`) plus summary stats. SamplePointLoader + AccessibilityLoader
rebuild the in-memory osmnx graph via `graph_from_gdfs` on load (lossless for
node coords + edge length/geometry), so routing + the legacy
`consolidate_intersections` density path are byte-for-byte equivalent. It exists so accessibility indicators have an offline,
reproducible graph — legacy v0 derived the network from a live Overpass
query at runtime, which broke reproducibility and made airgapped deploys
impossible. v2 reads the OSM bytes from `upstreams["osm"]` via `pyrosm`
and runs the unchanged OSMnx prune / consolidate / project pipeline on
top.

## 2. Identity

- **Integration role** — `network`
- **Provider** — `derived` (consumes OsmLoader's PBF; no fetch of its own, unless `pbf_reader="overpass"`)
- **Standardized contract** — `network_v1`
- **Required upstreams** — `region`, `osm`
- **Optional upstreams** — none
- **Produces** — feature type `network` (one sentinel feature); no relationships; no observations

## 3. Configuration parameters

`NetworkLoaderParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `str` | — | always | Pre-registered `feature_type.id` for the `network` sentinel feature (`geometry_family="polygon"` — the sentinel carries the AOI polygon as its geometry). |
| `region_record_ref` | `str` | `project_region` | — | `source_record_ref` of the upstream RegionLoader feature whose polygon bounds the extraction. |
| `profile` | `Literal["walking","cycling","driving"]` | `walking` | — | Travel-mode profile the network is built for; drives the OSM edge filter. Resolves to a pyrosm/osmnx network_type + filters via `network_profiles.NETWORK_PROFILES` — no mode-specific constant is hardcoded in the loader. (Set from `ProjectConfig.street_network.profile`.) |
| `pbf_reader` | `Literal["pyrosm","overpass"]` | `pyrosm` | — | `pyrosm`: offline, reproducible, reads OsmLoader's PBF (modern v2). `overpass`: online Overpass query via `osmnx.graph_from_polygon` — legacy v0 reproducibility mode; requires internet at apply time. |
| `overpass_date` | `str \| None` | `None` | — | ISO-8601 timestamp/date pinning a historical Overpass snapshot. Only meaningful when `pbf_reader="overpass"`. |
| `overpass_filter_override` | `str \| None` | `None` | — | Advanced: override the profile's Overpass-QL `custom_filter`. `None` uses the profile default (walking → Boeing & Higgs 2022 regex; cycling/driving → osmnx built-in). Only meaningful when `pbf_reader="overpass"`. |
| `edge_filter_overrides` | `list[str] \| None` | `None` | — | Advanced: override the profile's pyrosm highway-exclude list (patches `pyrosm.config.Conf`). `None` uses the profile default (walking → pyrosm built-in; legacy-parity example keeps `cycleway`). |
| `retain_all` | `bool` | `False` | — | `False` (legacy default) drops everything except the largest weakly-connected component. `True` keeps every island (and any mapping-error isolates). |
| `intersection_tolerance_m` | `float \| None` | `10.0` | — | `osmnx.consolidate_intersections` tolerance — merge nodes within this many metres. `None` skips consolidation. Applied after projection so the tolerance is metric. |
| `connection_threshold` | `int \| None` | `None` | — | Drop weakly-connected components with fewer nodes than this. `None` keeps every component the largest-component / `retain_all` logic produced. |
| `target_crs` | `str` | — (resolver-set) | always | Metric CRS for `ox.project_graph`. Set by the resolver from the project's `metric_crs` (no baked-in default). Must be metric (consolidation + length metrics assume metres). Legacy parity = project `metric_crs = EPSG:3857`. |
| `apply_osmnx_simplify` | `bool` | `False` | — | Run `osmnx.simplify_graph` after `graph_from_gdfs`, collapsing degree-2 chain nodes into edge geometry. Enable for legacy-parity graphs and topology-only indicators; leave `False` for raw-topology and modern calibrated slugs. |

The `_consistent_consolidation` model validator enforces
`intersection_tolerance_m > 0` (when set) and `connection_threshold >= 1`
(when set).

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `NetworkLoaderParams` and resolve
   `feature_type_id`.
2. Resolve the upstream OSM raw PBF from `upstreams["osm"].raw_asset.path`
   (raising if the asset is missing or the file is gone from disk).
3. Pick the upstream region polygon by a strict `source_record_ref`
   match. The edge-effect-mitigation buffer (legacy `study_buffer`) is not
   applied here — it is emitted once by RegionLoader as the
   `project_region_buffered` feature; when `ProjectConfig.region_buffer_m > 0`
   the resolver points `region_record_ref` at that buffered region so the
   graph is built from it.
4. Build the graph (`_build_graph`): read the network — `pyrosm`
   `get_network` from the PBF, or `ox.graph_from_polygon` against Overpass
   when `pbf_reader="overpass"` — adapt pyrosm's columns/index to the
   OSMnx contract (`_prepare_for_osmnx`), and assemble a NetworkX graph.
5. Apply the gated pipeline in order: `simplify_graph` (if
   `apply_osmnx_simplify`), largest-component prune (if not `retain_all`),
   component-size prune (if `connection_threshold` set), `project_graph`
   to `target_crs`, edge-geometry reprojection, and
   `consolidate_intersections` (if `intersection_tolerance_m` set)
   followed by `_repair_consolidated_edges`.
6. Validate the graph **before** writing any artifact — fewer than one
   node or one edge raises `ExpectationSuiteFailed` so no useless artifact
   lands on disk.
7. Persist the graph (`_persist_network`): write `nodes.parquet` (osmid, x, y,
   Point) and `edges.parquet` (u, v, key, length, LineString) as
   GeoArrow-encoded GeoParquet to a per-run staging dir under `ctx.work_dir`
   (shared writer `_network_io.write_network_parquet`), SHA-256 the combined
   bytes, and atomically promote both to a content-addressed directory under
   `ctx.artifact_dir / <sha[:8]>/`.
8. Emit one sentinel `network` `FeatureWrite` — geometry = the AOI
   polygon, `attributes_json` = `nodes_path`/`edges_path`/`artifact_format`
   (`"geoparquet"`)/`artifact_sha256` plus `n_nodes`, `n_edges`, `target_crs`,
   `profile`, `retain_all`, `intersection_tolerance_m`,
   `connection_threshold`, `apply_osmnx_simplify` — wrapped in a
   `CuratedWriteBatch`.

## 5. Validation & expectations

`NetworkExpectations` extends `ExpectationSet` with two network-specific
floors on top of the four inherited fields:

- `expected_min_features` — `1`; one sentinel feature per apply.
- `expected_min_nodes` — `1`; the graph must carry at least one node.
- `expected_min_edges` — `1`; the graph must carry at least one edge.
- `expected_min_observations` — `0` (inherited default); NetworkLoader
  emits no observations.
- `expected_min_relationships` — `0` (inherited default); it emits no
  relationships.
- `suite_failure_threshold` — `0.2` (inherited default).

The node/edge minimums are not enforced via `expected_min_features`
(which is always `1` here, since the routability lives in the sentinel's
payload, not its row count). Instead `derive` raises
`ExpectationSuiteFailed` directly when `n_nodes < 1` or `n_edges < 1`,
before any artifact is persisted.

## 6. Error conditions

- `ValueError` — model-validator rejection (`intersection_tolerance_m`
  not positive, `connection_threshold < 1`); the OSM upstream did not
  propagate a `raw_asset`; the named `region_record_ref` not found
  upstream; `ctx.artifact_dir` is `None` (a deployment misconfig — the
  durable artifact root is unset); pyrosm returned no network for the
  requested `profile`.
- `FileNotFoundError` — the upstream OSM raw PBF is referenced but
  missing on disk (Raw zone cleaned between loaders, or a skipped
  OsmLoader fetch step).
- `ExpectationSuiteFailed` — the built graph has zero nodes or zero
  edges (wrong AOI, wrong `profile`, or a PBF that does not cover
  the region); raised with a structured `value_out_of_range` error code.

## 7. Legacy parity

NetworkLoader carries several legacy-parity knobs. `pbf_reader="overpass"`
reproduces legacy `_03_create_network_resources.py` exactly, including
Overpass snapshot subtleties — paired with `overpass_date` to pin a
historical snapshot and `overpass_filter_override` for a custom regex
(the `walking` profile already defaults to the Boeing & Higgs 2022
regex). Legacy's `study_buffer` 1.6 km `ST_Buffer` of the urban
polygon before network derivation is reproduced by setting
`ProjectConfig.region_buffer_m=1600` — RegionLoader emits the buffered
region and the resolver points NetworkLoader's `region_record_ref` at it
(no per-loader buffer knob).
`edge_filter_overrides` set to the legacy walk list keeps `cycleway` in
the walk network (pyrosm's default drops it). `apply_osmnx_simplify=True`
mirrors legacy's osmium → osmnx pipeline, which simplified by default.
M10.6.4 measured on Las Palmas (legacy target 14,617 nodes / 20,739
edges): the modern default (`apply_osmnx_simplify=False`,
`intersection_tolerance_m=12`) yields 15,965 / 19,954; the residual gap
is a pyrosm-vs-osmium reader difference rather than a pipeline knob.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract; Raw zone content-addressing
- [`16_SECURITY_AND_DEPLOYMENT.md`](../../16_SECURITY_AND_DEPLOYMENT.md) — single-tenant single-machine v1 posture (no PostGIS/pgRouting)
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
