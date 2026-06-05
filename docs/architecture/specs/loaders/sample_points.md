---
loader_class: SamplePointLoader
module: ghsci.loaders.builtins.sample_point
integration_role: sample_points
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [network, raster_grid, region]
optional_upstream_loaders: []
produces_feature_types: [sample_point]
produces_relationship_kinds: [spatial_containment]
produces_observation_keys: []
parameters_model: SamplePointLoaderParams
parameters_fields:
  [clip_to_grid_cells, feature_type_id, grid_crs, interval_m, origin_model, region_record_ref, source_record_ref_prefix]
expectation_set: SamplePointExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships, suite_failure_threshold]
---

# SamplePointLoader specification

## 1. Purpose

`SamplePointLoader` generates accessibility **origin points** and writes
`spatial_containment` relationships from grid cells to those points. It
is the foundation loader for the indicator subsystem: every sample-point
indicator (Family 1-3) reads observations attached to the features this
loader emits, and every grid-cell + city-grain indicator (Family 4-5)
walks the `region → grid_cell → sample_point` closure written here. Note
the plural integration role and filename (`sample_points`) against the
singular class name (`SamplePointLoader`) and module (`sample_point`).

The `origin_model` parameter selects how origin points are placed, while
keeping the produced feature type (`sample_point`) and the whole
downstream indicator graph identical — the indicators stay input-agnostic:

- `street_sample_points` (default; GHSCI method, Liu et al. 2022) —
  points interpolated every `interval_m` along the network, then
  point-in-polygon assigned to a containing grid cell.
- `grid` (industry-standard method — r5py / Conveyal / IPEA) — exactly
  one origin at each grid-cell centroid, with a 1:1 containment edge to
  that cell. Per-cell aggregation (Family 4) becomes an identity rather
  than a mean over many points.

## 2. Identity

- **Integration role** — `sample_points`
- **Provider** — `derived` (no external fetch; consumes upstream loader output)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — `region`, `network`, `raster_grid`
- **Optional upstreams** — none
- **Produces** — feature type `sample_point`; relationship kind `spatial_containment`; no observations

## 3. Configuration parameters

`SamplePointLoaderParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `str` | — | always | The pre-registered `feature_type.id` for `sample_point` (`geometry_family="point"`), stamped on every emitted feature row. |
| `region_record_ref` | `str` | `project_region` | — | Source-record-ref of the upstream region feature. |
| `origin_model` | `Literal["street_sample_points","grid"]` | `street_sample_points` | — | Where origins come from (set by the resolver from `street_network.origin_model`). `street_sample_points` interpolates along the network; `grid` emits one origin per grid-cell centroid (1:1 containment). Under `grid` the per-edge knobs (`interval_m`, `clip_to_grid_cells`, `source_record_ref_prefix`) do not apply. |
| `interval_m` | `float` | `30.0` | `origin_model="street_sample_points"` | Spacing between consecutive sample points along each network edge, in metres. Default 30 m matches GHSCI v0 + Higgs et al. 2019. Must be `> 0`; values `<10` start producing coincident points within OSMnx's edge-resolution noise floor. |
| `grid_crs` | `str` | — | always | The CRS the upstream grid loader writes its grid_cell polygons in. No default — making it explicit keeps the contract visible and drift detectable. For v1 `GridLoader` set `"EPSG:4326"`. The loader reprojects grid cells into the network CRS before the containment test. |
| `source_record_ref_prefix` | `str` | `sp` | — | Prefix for synthesized `source_record_ref` values — a zero-padded point index is appended (`sp_00000123`). |
| `clip_to_grid_cells` | `bool` | `False` | — | When `True`, emit only sample points that fall inside at least one grid cell. When `False` (default), emit every point along every edge regardless of grid_cell coverage. |

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `SamplePointLoaderParams`.
2. Rebuild the OSMnx graph from the upstream `network` sentinel
   feature's GeoArrow GeoParquet `nodes.parquet` + `edges.parquet`
   (`attributes_json["nodes_path"]` / `["edges_path"]`), via the shared
   `_network_io.load_network_graph` helper.
3. Load grid_cell features from the upstream `raster_grid` loader
   (raises if zero), then reproject each cell polygon from `grid_crs`
   into the network's CRS (the network CRS is read from the graph and
   used for all origin geometry, so AccessibilityLoader snaps origins
   to the graph identically for both models).
4. Branch on `origin_model`:
   - **`grid`** — emit exactly one `sample_point` at each reprojected
     cell's centroid, with a 1:1 `spatial_containment` edge to that
     cell. The id is a deterministic `uuid5` keyed off the cell's
     stable `source_record_ref` (`gc_<cell_ref>`); `attributes_json`
     records `origin_model="grid"` and the cell ref. No edge walk and
     no STRtree are needed (containment is known). Return here.
   - **`street_sample_points`** — build an STRtree over the reprojected
     cells for fast containment queries, then continue with steps 5-7.
5. Walk every network edge, deriving its LineString geometry, and
   emit a `sample_point` `Point` every `interval_m` along it.
6. For each sample point, run an STRtree-backed point-in-polygon test
   against the reprojected grid cells (`covers`, lowest-index match
   wins). When `clip_to_grid_cells` is set and no cell contains the
   point, skip it.
7. Emit one `sample_point` `FeatureWrite` per retained point with a
   deterministic `uuid5` id, WKB geometry, and an `attributes_json`
   recording the edge endpoints and point index; emit a
   `spatial_containment` `RelationshipWrite` (parent = grid_cell,
   child = sample_point) whenever a containing cell was found.
8. Return an atomic `CuratedWriteBatch` with the features and
   relationships together.

## 5. Validation & expectations

`SamplePointExpectations` sets `expected_min_features = 1` and
`expected_min_relationships = 1` — a real-city apply produces tens of
thousands of each, while synthetic micro-graph tests may produce only
one or two; the gate is a backstop against an empty derivation.
`expected_min_observations` and `suite_failure_threshold` keep their
`ExpectationSet` defaults (`0`, `0.2`).

## 6. Error conditions

- `ValueError` — `interval_m <= 0`; the upstream `raster_grid` loader
  produced zero features; or the `network` sentinel feature is absent
  from the upstream network loader's results.
- `FileNotFoundError` — a network graph artifact referenced by the
  sentinel's `attributes_json["nodes_path"]` / `["edges_path"]` is not on
  disk.

All `ValueError`s are re-raised uniformly by the runner as a loader
registry error.

## 7. Legacy parity

`clip_to_grid_cells` reproduces legacy GHSCI v0's interaction between
the network `study_buffer` step and the urban-centre grid: legacy v0
extended the pedestrian network outside the urban polygon to capture
peripheral edges, but kept sample points inside the urban polygon. The
v2 `RasterGridLoader` clips grid cells to the urban polygon, so
`clip_to_grid_cells=True` drops sample points along buffer edges that
fall outside any grid cell. Without it, suburban sample points get
density observations alongside urban ones, and the within-city
z-score standardisation in `sp_walkability_index__legacy` mixes urban
and suburban distributions. Modern v2 analyses without a network
buffer leave it at the `False` default.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`M10_PLAN.md`](../../M10_PLAN.md) — slice 10.1: the sample-point foundation loader
- [`07_INDICATOR_ARCHITECTURE.md`](../../07_INDICATOR_ARCHITECTURE.md) — the indicator subsystem this loader feeds
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
