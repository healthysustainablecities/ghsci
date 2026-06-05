---
loader_class: AccessibilityLoader
module: ghsci.loaders.builtins.accessibility
integration_role: accessibility
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [network, open_space, poi, raster_grid, sample_points]
optional_upstream_loaders: [gtfs]
produces_feature_types: []
produces_relationship_kinds: []
produces_observation_keys:
  [
    distance_to_nearest_convenience_m,
    distance_to_nearest_fresh_food_market_m,
    distance_to_nearest_pt_stop_m,
    distance_to_nearest_pt_stop_with_headway_le_20min_m,
    distance_to_nearest_pt_stop_with_headway_le_30min_m,
    distance_to_nearest_public_open_space_any_m,
    distance_to_nearest_public_open_space_large_m,
    distance_to_nearest_public_transport_osm_m,
    intersection_density_within_1000m_network_per_sqkm,
    population_within_1000m_network_per_sqkm,
  ]
parameters_model: AccessibilityLoaderParams
parameters_fields:
  [accessibility_distance_m, density_buffer_m, density_formula, grid_cells_crs, gtfs_crs, intersection_count_tolerance_m, open_space_crs, poi_crs, pop_attribute_key, target_year]
expectation_set: AccessibilityExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships, suite_failure_threshold]
---

# AccessibilityLoader specification

## 1. Purpose

`AccessibilityLoader` computes **per-sample-point distance to nearest
destination** across 8 categories, plus 2 neighbourhood-density
observations, via `rustworkx` multi-source Dijkstra. It is the
heavyweight of the M10 plan: it replaces ~600 LOC of legacy custom
per-sample Dijkstra in a Python loop with a thin wrapper over
`rustworkx`'s batch shortest-path engine (Rust-backed, actively
maintained, same `O((V+E) log V)` per category implemented via the
standard virtual super-source pattern). Its 10 observation keys feed
directly into the Family-1 and Family-2 indicator decorators.

## 2. Identity

- **Integration role** — `accessibility`
- **Provider** — `derived` (no external fetch; reads upstream loader
  output)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — `network`, `sample_points`, `poi`,
  `open_space`, `raster_grid` (the region is reached transitively; this
  loader never reads it directly)
- **Optional upstreams** — `gtfs`. A project without transit still
  produces walkable destinations; `derive()` handles
  `upstreams["gtfs"] is None` via the per-category skip in the
  destination loop. The resolver wires `GtfsLoader` when transit is
  configured and leaves it absent otherwise.
- **Produces** — no feature types, no relationships; **10 observation
  keys**. The 8 distance keys are the `DESTINATION_CATEGORIES` slugs —
  `distance_to_nearest_{fresh_food_market, convenience,
  public_transport_osm, public_open_space_any, public_open_space_large,
  pt_stop, pt_stop_with_headway_le_30min, pt_stop_with_headway_le_20min}_m`.
  The 2 density keys —
  `population_within_1000m_network_per_sqkm` and
  `intersection_density_within_1000m_network_per_sqkm` — assume the
  default `density_buffer_m=1000` in the static `produces_observation_keys`
  declaration. When the buffer is overridden the loader emits
  `population_within_<buffer>m_network_per_sqkm` /
  `intersection_density_within_<buffer>m_network_per_sqkm` instead; the
  `dynamic_observation_keys(params)` classmethod reports those buffer-derived
  keys so the planner (`resolver._resolve_schedulable_indicator_slugs`) keeps
  Family-2/3 density indicators schedulable under a non-default buffer.

## 3. Configuration parameters

`AccessibilityLoaderParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `accessibility_distance_m` | `float` | `1500.0` | — | Maximum search radius for nearest-destination queries, in metres. Legacy GHSCI v0 default; balances research validity vs compute. Must be `> 0`. |
| `poi_crs` | `str` | — | always | CRS of upstream `PoiLoader` features. No default — explicit per-upstream CRS catches a divergent loader variant at param-validation time. |
| `open_space_crs` | `str` | — | always | CRS of upstream `OpenSpaceLoader` features. Same explicit-no-default posture. |
| `gtfs_crs` | `str` | — | always | CRS of upstream `GtfsLoader` features. Same posture. |
| `grid_cells_crs` | `str \| None` | `None` | density active | CRS of upstream `RasterGridLoader` features. Required when `target_year` is set; setting `target_year` without it raises at param construction. |
| `density_buffer_m` | `float` | `1000.0` | — | Network-buffer radius for the population + intersection density observations. Matches GHSCI v0 + Higgs et al. 2019. Must be a finite positive number. |
| `target_year` | `int \| None` | `None` | — | Year of `RasterGridLoader`'s population observations, used to build `population_total_<year>` when `pop_attribute_key` is unset. `None` skips density emission entirely. |
| `pop_attribute_key` | `str \| None` | `None` | — | Override for the observation key the density path reads from grid cells. `None` uses `f"population_total_{target_year}"`. The resolver passes the value `RasterGridLoader` was actually configured with. |
| `intersection_count_tolerance_m` | `float \| None` | `None` | — | `None` (modern): an intersection is any node with degree ≥ 3. A positive float (legacy): a cluster from `osmnx.consolidate_intersections(tolerance=…)`; legacy default 12 m. |
| `density_formula` | `Literal["network_buffer_sum","unique_cell_mean"]` | `network_buffer_sum` | — | `network_buffer_sum` (modern): `Σ(reachable_node_attr) / (π·buffer_km²)`. `unique_cell_mean` (legacy v0 parity): mean of the unique reached cells' pre-computed densities. |

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `AccessibilityLoaderParams`. Rebuild the
   OSMnx graph from the `network` upstream sentinel's GeoArrow GeoParquet
   `nodes.parquet` + `edges.parquet` (via the shared
   `_network_io.load_network_graph` helper) and load the sample points
   from the `sample_points` upstream; return an empty batch if there are
   no sample points.
2. Build a `rustworkx.PyGraph` (undirected; parallel edges folded to the
   shortest length) and a `scipy.spatial.KDTree` over node coordinates
   once — reused across all 8 categories. Snap each sample point to its
   nearest network node via the KDTree.
3. For each category in `DESTINATION_CATEGORIES`: skip when its upstream
   role (`poi` / `open_space` / `gtfs`) is absent — `gtfs` being the
   optional upstream most likely to be missing. Filter the upstream's
   features by the category predicate (`category`, `area_ha_ge`, `all`,
   `headway_le`), reproject each destination from its per-upstream CRS
   into the network CRS, and collapse open-space polygons to a
   representative point.
4. Run multi-source Dijkstra (`_batch_nearest_distance`): add a virtual
   super-source connected to every destination node with zero-weight
   edges, run a bounded `dijkstra_search` with a `PruneSearch` cutoff
   visitor at `accessibility_distance_m`, then restore the graph by
   removing the super-source. Emit one `ObservationWrite` per
   (sample_point, category) under `distance_to_nearest_{category}_m`;
   unreachable destinations emit a `quality_flag="null"` observation so
   indicator soft-thresholds score 0.
5. **Density emission** (opt-in: only when both `target_year` and
   `grid_cells_crs` are set). Requires the `raster_grid` upstream — if it
   is missing at apply time the step raises loud (an orchestration-
   contract bug). Pre-compute per-node population share (each cell's
   population split equally over its internal nodes) and a per-node
   intersection flag, then for each sample point run a bounded Dijkstra
   from its snapped node and aggregate over the reachable set per the
   selected `density_formula`. Emit
   `population_within_<buffer>m_network_per_sqkm` and
   `intersection_density_within_<buffer>m_network_per_sqkm`.
6. Return a `CuratedWriteBatch` carrying all observations (no features).

## 5. Validation & expectations

`AccessibilityExpectations` overrides one inherited gate.

- `expected_min_observations` — set to `1`: at least one observation.
  Tests with empty destinations or sample points produce `0`;
  production runs always emit thousands.
- `expected_min_features`, `expected_min_relationships` — inherited;
  keep the `ExpectationSet` default of `0` (the loader produces
  neither).
- `suite_failure_threshold` — inherited; default `0.2`.

## 6. Error conditions

- `ValueError` — `accessibility_distance_m` is not `> 0`, or
  `density_buffer_m` is not a finite positive number (field validators);
  `target_year` is set but `grid_cells_crs` is `None` (model validator —
  density emission is all-or-nothing); the `network` upstream produced no
  sentinel feature; an unknown destination `predicate_kind`; density
  emission is enabled but the `raster_grid` upstream is missing from the
  apply graph.
- `FileNotFoundError` — the network artifact path recorded on the
  `network` sentinel is missing on disk.

## 7. Legacy parity

Three knobs reproduce legacy GHSCI v0 behavior.
`density_formula="unique_cell_mean"` restores the legacy
`_11_neighbourhood_analysis.py` formula (mean of unique reached cells'
densities) — the modern `network_buffer_sum` is typically ~55% of it
because real urban network buffers cover roughly half the geometric disc
area. `intersection_count_tolerance_m` set to a positive float restores
the legacy `ox.consolidate_intersections(rebuild_graph=False,
dead_ends=False)` cluster definition (documented legacy default 12 m;
note the pyrosm-vs-osmium reader drift makes ~20 m the closer Las Palmas
match). `accessibility_distance_m=1500` is itself the legacy radius. The
optional `gtfs` upstream — a project without transit still produces
walkable destinations — has no legacy analogue; legacy assumed transit
data was always present.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`10_INDICATOR_EXECUTION.md`](../../10_INDICATOR_EXECUTION.md) — how the planner consumes produced observation keys
- [`11_INDICATOR_CATALOG.md`](../../11_INDICATOR_CATALOG.md) — the Family-1 / Family-2 indicators that read these observations
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
