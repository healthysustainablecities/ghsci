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
parameters_fields:
  [apply_osmnx_simplify, connection_threshold, edge_filter_overrides, feature_type_id, overpass_cache_window, overpass_date, overpass_filter_override, pbf_reader, profile, region_record_ref, retain_all, target_crs]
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
`artifact_sha256`) plus summary stats. SamplePointLoader + the accessibility
indicators rebuild the in-memory osmnx graph via `graph_from_gdfs` on load (lossless for
node coords + edge length/geometry), so routing + the intersection-density
count operate on the same on-disk graph. It exists so accessibility indicators
have an offline, reproducible graph — legacy v0 derived the network from a live
Overpass query at runtime, which broke reproducibility and made airgapped
deploys impossible. v2 reads the OSM bytes from `upstreams["osm"]` via `pyrosm`
and runs the standard OSMnx simplify / prune / project pipeline on top — the
**simplified** graph (intersection nodes joined by polyline edges) is the
routable representation. It does **not** run
`consolidate_intersections(rebuild_graph=True)`: rebuilding the routing graph
that way collapses dense intersection clusters into super-nodes with straight
radial connectors (a map "starburst" + corrupt routing topology). Intersection
density is counted non-destructively in the accessibility density indicators
(`rebuild_graph=False`).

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
| `profile` | `Literal["ghsci_pedestrian","walking","cycling","driving"]` | `ghsci_pedestrian` | — | Travel-mode profile the network is built for; drives the OSM edge filter. `ghsci_pedestrian` (default) is the published GHSCI methodology network — the Boeing & Higgs 2022 custom Overpass filter (byte-identical to legacy v0's `network_analysis.pedestrian` query) under the overpass reader, and the legacy-parity highway-exclude list under pyrosm. `walking`/`cycling`/`driving` are the pure OSMnx/pyrosm built-in filters. Resolves via `network_profiles.NETWORK_PROFILES` — no mode-specific constant is hardcoded in the loader. (Set from `ProjectConfig.street_network.profile`. Existing drafts saved when `walking` still meant the published filter are auto-migrated to `ghsci_pedestrian` by global migration 0007; `walking` now means the OSMnx built-in walk filter.) |
| `pbf_reader` | `Literal["overpass","pyrosm"]` | `overpass` | — | `overpass` (default): online Overpass query via `osmnx.graph_from_polygon` — legacy v0 reproducibility mode; requires internet at apply time. `pyrosm`: offline, reproducible, reads OsmLoader's PBF. |
| `overpass_date` | `str \| None` | `None` | — | ISO-8601 timestamp/date pinning a historical Overpass snapshot — the strict reproducibility option; setting it disables the freshness window. Only meaningful when `pbf_reader="overpass"`. The overpass reader has no `source_fingerprint`, so the idempotency key comes from params + upstream ids alone; freshness of a dateless config is governed by `overpass_cache_window`. A dateless config with the window disabled pins the first apply's graph until "Refresh sources" or a config change. |
| `overpass_cache_window` | `str \| None` | — (resolver-set) | — | Freshness-window token derived by the resolver from `street_network.overpass_max_age_days` (epoch-anchored window start date, e.g. `"2026-06-21"`). Enters the ingestion idempotency key ONLY — never sent to Overpass, so rebuilds query *current* data: same token within a window → cached graph reused; window rolls → next apply rebuilds. `None` = no windowing (explicit `overpass_date`, freshness disabled, or pyrosm reader). |
| `overpass_filter_override` | `str \| None` | `None` | — | Advanced: override the profile's Overpass-QL `custom_filter`. `None` uses the profile default (ghsci_pedestrian → Boeing & Higgs 2022 regex; walking/cycling/driving → osmnx built-in). Only meaningful when `pbf_reader="overpass"`. |
| `edge_filter_overrides` | `list[str] \| None` | `None` | — | Advanced: override the profile's pyrosm highway-exclude list (patches `pyrosm.config.Conf`). `None` uses the profile default (ghsci_pedestrian → the legacy-parity list that keeps `cycleway`; walking → pyrosm built-in). |
| `retain_all` | `bool` | `False` | — | `False` (default) drops everything except the largest weakly-connected component. `True` keeps every island (and any mapping-error isolates). |
| `connection_threshold` | `int \| None` | `None` | — | Drop weakly-connected components with fewer nodes than this. `None` keeps every component the largest-component / `retain_all` logic produced. |
| `target_crs` | `str` | — (resolver-set) | always | Metric CRS for `ox.project_graph`. Set by the resolver from the project's `metric_crs` (no baked-in default). Must be metric (length metrics assume metres); `EPSG:3857` is a reasonable global default. |
| `apply_osmnx_simplify` | `bool` | `True` | — | Topological simplification: collapse degree-2 chain nodes into edge geometry (intersection nodes joined by polyline edges). `True` (default) is the standard routable representation; set `False` only for the rare indicator that needs raw shape-vertex topology. Honoured at a different point per reader (see §4 step 5) — pyrosm runs `osmnx.simplify_graph` after `graph_from_gdfs`; overpass passes the flag *into* `graph_from_polygon` so osmnx simplifies before its final polygon truncation (legacy-identical boundary-node retention). |

`connection_threshold` is `PositiveInt | None` (so `>= 1` when set).

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `NetworkLoaderParams` and resolve
   `feature_type_id`.
2. Resolve the upstream OSM raw PBF from `upstreams["osm"].raw_asset.path`
   (raising if the asset is missing or the file is gone from disk).
3. Pick the upstream region polygon by a strict `source_record_ref`
   match. The edge-effect-mitigation buffer (legacy `study_buffer`) is not
   applied here — it is emitted once by RegionLoader as the
   `project_region_buffered` feature; when `ProjectConfig.region.buffer_m > 0`
   the resolver points `region_record_ref` at that buffered region so the
   graph is built from it.
4. Build the graph (`_build_graph`): read the network — `pyrosm`
   `get_network` from the PBF, or `ox.graph_from_polygon` against Overpass
   when `pbf_reader="overpass"` — adapt pyrosm's columns/index to the
   OSMnx contract (`_prepare_for_osmnx`), and assemble a NetworkX graph.
5. Apply the gated pipeline in order: topological simplification (if
   `apply_osmnx_simplify`, the default), largest-component prune (if not
   `retain_all`), component-size prune (if `connection_threshold` set),
   `project_graph` to `target_crs`, and edge-geometry reprojection. The
   routing graph is never rebuilt by `consolidate_intersections`.
   **Simplification site differs by reader**: under `pyrosm` it is an
   external `ox.simplify_graph` on the clipped graph; under `overpass` the
   flag is passed into `ox.graph_from_polygon`, which simplifies the
   +500 m-buffered download and then truncates to the polygon **without
   re-simplifying** — retaining boundary degree-2 nodes whose cross street
   lies just outside the polygon. Legacy v0 relies on exactly this internal
   ordering; an external post-truncation simplify on the overpass path
   would collapse those nodes and break legacy graph parity. The overpass
   date pin keeps osmnx's `{timeout}`/`{maxsize}` placeholders in
   `overpass_settings` (attic queries are slow — no hardcoded short
   timeout).
   The build + persist (steps 5–7) run inside the **Tier-2 input-addressed
   artifact cache** (`_artifact_cache.get_or_build`), keyed by
   `ctx.input_fingerprint` (the runner idempotency material: params + upstream
   OSM/region identity) under `ctx.artifact_dir/graph/<fp16>/`. On a **cache
   hit** the entire pyrosm/osmnx build is **skipped** — the sentinel is emitted
   from the cached `nodes.parquet`/`edges.parquet` + a small `meta.json` (node/
   edge counts, `artifact_sha256`). Any network param (profile, simplify, prune,
   filters, `target_crs`) or upstream change → a new fingerprint → a rebuild;
   `ctx.force_refresh` rebuilds regardless (and, for `pbf_reader="overpass"`,
   re-queries for the latest snapshot). This replaces the prior *output*-
   addressed scheme (`<artifact_dir>/<sha[:8]>`), which had to build the graph
   first just to compute the path — so a rebuild rebuilt the graph every time.
6. Validate the graph **before** writing any artifact — fewer than
   `expected_min_nodes` nodes or `expected_min_edges` edges (read off the
   spec's `NetworkExpectations`; defaults 1/1) raises `ExpectationSuiteFailed`
   inside the cached build, so no useless artifact lands on disk.
7. Persist the graph: write `nodes.parquet` (osmid, x, y, Point) and
   `edges.parquet` (u, v, key, length, LineString) as GeoArrow-encoded
   GeoParquet (shared writer `ghsci.spatial.network_io.write_network_parquet`), SHA-256 the
   combined bytes into `meta.json`, and let `get_or_build` atomically promote
   the staging dir to the input-addressed landing.
8. Emit one sentinel `network` `FeatureWrite` — geometry = the AOI
   polygon, `attributes_json` = `nodes_path`/`edges_path`/`artifact_format`
   (`"geoparquet"`)/`artifact_sha256` plus `n_nodes`, `n_edges`, `target_crs`,
   `profile`, `retain_all`, `connection_threshold`, `apply_osmnx_simplify`
   — wrapped in a `CuratedWriteBatch`.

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
`ExpectationSuiteFailed` directly when `n_nodes < expected_min_nodes` or
`n_edges < expected_min_edges`, before any artifact is persisted. The
floors are read off the loader spec's `expectation_set` (the same channel
`LoaderRunner._evaluate_expectations` uses), so a subclass that
re-decorates with a stricter `NetworkExpectations` actually raises the
gate; the defaults keep the behavior at 1/1.

## 6. Error conditions

- `ValueError` — param rejection (`connection_threshold < 1`); the OSM
  upstream did not propagate a `raw_asset`; the named `region_record_ref`
  not found upstream; `ctx.artifact_dir` is `None` (a deployment misconfig —
  the durable artifact root is unset); pyrosm returned no network for the
  requested `profile`.
- `FileNotFoundError` — the upstream OSM raw PBF is referenced but
  missing on disk (Raw zone cleaned between loaders, or a skipped
  OsmLoader fetch step).
- `ExpectationSuiteFailed` — the built graph has zero nodes or zero
  edges (wrong AOI, wrong `profile`, or a PBF that does not cover
  the region); raised with a structured `value_out_of_range` error code.

## 7. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract; Raw zone content-addressing
- [`16_SECURITY_AND_DEPLOYMENT.md`](../../16_SECURITY_AND_DEPLOYMENT.md) — single-tenant single-machine v1 posture (no PostGIS/pgRouting)
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
