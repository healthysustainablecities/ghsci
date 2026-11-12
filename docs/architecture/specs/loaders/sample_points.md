---
loader_class: SamplePointLoader
module: ghsci.loaders.builtins.sample_point
integration_role: sample_points
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [network, open_space, osm, raster_grid, region]
optional_upstream_loaders: []
produces_feature_types: [sample_point]
produces_relationship_kinds: [spatial_containment]
produces_observation_keys: []
parameters_model: SamplePointLoaderParams
parameters_fields:
  [analysis_region_record_ref, clip_to_grid_cells, dedup_coincident, exclude_highways, exclude_open_space, feature_type_id, grid_crs, integer_offsets, interval_m, open_space_surface, origin_model, origin_pop_threshold, region_record_ref, source_record_ref_prefix]
expectation_set: SamplePointExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships]
---

# SamplePointLoader specification

## 1. Purpose

`SamplePointLoader` generates specialised pedestrian/walkability **sample points** and writes
`spatial_containment` relationships from grid cells to those points. It
is the foundation loader for the indicator subsystem: every sample-point
indicator (Family 1-3) reads observations attached to the features this
loader emits, and every grid-cell + city-grain indicator (Family 4-5)
walks the `region → grid_cell → sample_point` containment chain written here
(transitive descendants recomputed on read from the base relationships). Note
the plural integration role and filename (`sample_points`) against the
singular class name (`SamplePointLoader`) and module (`sample_point`).

The internal `origin_model` parameter selects how specialised pedestrian
samples are placed. The resolver maps it from
`street_network.pedestrian_sample_model`; generic accessibility does not use
these features:

- `street_sample_points` (default; GHSCI method, Liu et al. 2022) —
  points interpolated every `interval_m` along the network, then
  point-in-polygon assigned to a containing grid cell.
- `grid` — exactly one pedestrian sample at each grid-cell point, with a
  1:1 containment edge to that cell.

## 2. Identity

- **Integration role** — `sample_points`
- **Provider** — `derived` (no external fetch; consumes upstream loader output)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — `region`, `network`, `raster_grid`, `open_space`, `osm`
  (the open-space features are read only when `exclude_open_space=True`, and the OSM data only with `open_space_surface="all_areas"`, but
  the upstreams are declared unconditionally — OpenSpaceLoader is in every
  default apply chain, and a static declaration keeps ordering deterministic)
- **Optional upstreams** — none
- **Produces** — feature type `sample_point`; relationship kind `spatial_containment`; no observations

## 3. Configuration parameters

`SamplePointLoaderParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `str` | — | always | The pre-registered `feature_type.id` for `sample_point` (`geometry_family="point"`), stamped on every emitted feature row. |
| `region_record_ref` | `str` | `project_region` | — | Source-record-ref of the upstream region feature (the resolver sets it to the buffered acquisition region when `region.buffer_m > 0`). |
| `analysis_region_record_ref` | `str \| None` | `None` | — | Source-record-ref of the **unbuffered analysis region** to clip origins to (the resolver sets it to `project_region`). When set, only origins whose geometry falls inside this polygon are emitted — legacy v0 `urban_sample_points` (`ST_Intersects(point, urban_study_region)`). This is the correct edge-effect clip: the network/destinations/density cells span the buffered region (so border origins route fairly into the buffer), but origins must stay in the analysis region or buffer points pollute the reported grid/city indicators. NOT the same as `clip_to_grid_cells` (grid cells span the buffered region). `None` = no clip (test/no-buffer paths). |
| `origin_model` | `Literal["street_sample_points","grid"]` | `street_sample_points` | — | Internal sample-generation strategy, mapped from `street_network.pedestrian_sample_model`. Under `grid` the per-edge knobs do not apply. |
| `interval_m` | `float` | `30.0` | `origin_model="street_sample_points"` | Spacing between consecutive sample points along each network edge, in metres. Default 30 m matches GHSCI v0 + Higgs et al. 2019. Must be `> 0`; values `<10` start producing coincident points within OSMnx's edge-resolution noise floor. |
| `grid_crs` | `str` | — | always | The CRS the upstream grid loader writes its grid_cell polygons in. No default — making it explicit keeps the contract visible and drift detectable. For v1 `RasterGridLoader` set `"EPSG:4326"`. The loader reprojects grid cells into the network CRS before the containment test. |
| `source_record_ref_prefix` | `str` | `sp` | — | Prefix for synthesized `source_record_ref` values — a zero-padded point index is appended (`sp_00000123`). |
| `clip_to_grid_cells` | `bool` | `False` | — | When `True`, emit only sample points that fall inside at least one grid cell. When `False` (default), emit every point along every edge regardless of grid_cell coverage. |
| `dedup_coincident` | `bool` | `False` | — | When `True`, drop geometrically-coincident sample points (the duplicate points emitted where several edges share a start node), as legacy's `_07` does (`DELETE … st_equals`). Resolver-owned from the methodology (`dedup_junctions`); the project setting `sample_points.dedup_coincident` is not read. |
| `exclude_highways` | `tuple[str, ...]` | `()` | — | OSM `highway` values on which no sample point is placed (legacy `_07`: `WHERE highway NOT IN ('trunk','trunk_link')`). Matched against the edge's whole `highway` text, so a street tagged with several kinds (`residential\|trunk`) is kept. A mask on the walk, applied after the analysis clip and before the dedup, so the point counter does not move and an excluded point cannot shadow a neighbour's. Needs the network artifact's `highway` column (written by the legacy fold build); raises without it. Resolver-owned from the methodology (`origin_excluded_highways`); left out of the dump while empty. |
| `integer_offsets` | `bool` | `False` | — | When `True`, round `n1_distance` and `n2_distance` to whole metres, half to even (legacy `_07`: `ST_Length(...)::int`). Resolver-owned from the methodology (`origin_integer_offsets`); left out of the dump while `False`. |
| `open_space_surface` | `Literal["public","all_areas"]` | `public` | — | Which open space `exclude_open_space` keeps points out of. `public`: the upstream `open_space` features (public Areas of Open Space only). `all_areas`: every Area of Open Space, public or not, as legacy's `open_space_areas` (`_06`), built here from the upstream `osm` data in the network's CRS (the upstream features are stored in EPSG:4326, and the round trip moves a polygon corner by about a millimetre, which decides a point on it). Resolver-owned from the methodology (`origin_open_space_surface`); left out of the dump while `public`. |
| `exclude_open_space` | `bool` | `False` | — | When `True`, drop sample points whose geometry intersects an upstream `open_space` feature (points along paths *through* parks are not residential origins). GHSCI v0 behaviour (`_07`'s `DELETE … USING open_space_areas … ST_Intersects`), evaluated against the surface `open_space_surface` names: by default v2's **public** open-space features, under `legacy_v4_16` every Area of Open Space as legacy's `open_space_areas` table has them (not-public ones too; 160 of Las Palmas's origins lie in those). Applied after dedup (the legacy sequence), boundary-inclusive `intersects`. Raises when enabled without the `open_space` upstream in the chain. |
| `origin_pop_threshold` | `Threshold` | `{enabled:false}` (param-model **and** `SamplePointsConfig`) | — | Drop pedestrian samples whose containing grid cell holds fewer than `value` people (compared against `round(cell_population)`). Applied in the ingestion **Filter phase** for both pedestrian sample models (legacy `pop_min_threshold`). It never filters generic grid accessibility. **Off by default** since 2026-09-11 — accessibility is a property of location, not of habitation; the packaged Las Palmas example opts in to reproduce the published v0 origin set. Advanced setting. |

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `SamplePointLoaderParams`.
2. Load the network's canonical node and edge tables from the upstream
   `network` sentinel feature's GeoArrow GeoParquet `nodes.parquet` +
   `edges.parquet` (`attributes_json["nodes_path"]` / `["edges_path"]`), via
   the shared `_network_result.load_network_tables` helper, without building
   an OSMnx graph.
3. Load grid_cell features from the upstream `raster_grid` loader
   (raises if zero), then reproject each cell polygon from `grid_crs`
   into the network's CRS (the network CRS is read from the graph and
   used for all origin geometry, so the accessibility indicators snap origins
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
   emit a `sample_point` `Point` every `interval_m` along it. **Reciprocal
   edges are collapsed first**: an osmnx `MultiDiGraph` stores every two-way
   street as both `u→v` and `v→u`, so the walk skips an undirected pair
   (`(frozenset((u,v)), key)`) already seen — each physical segment is sampled
   once, not twice. This is always on (a sampling-grain correctness fix, not a
   config switch); routing stays undirected regardless of profile, and genuine
   parallel edges (same direction, different `key`) are preserved. The two
   edge-endpoint nodes are projected onto the edge geometry once per edge
   (`edge_geom.project(node)`, the legacy `ST_LineLocatePoint` measure,
   robust to the geometry being stored reversed vs `u→v`); each point's
   along-edge offset to either endpoint is the absolute difference against
   its own along-edge distance.
6. For each sample point, run an STRtree-backed point-in-polygon test
   against the reprojected grid cells (`covers`, lowest-index match
   wins). When `clip_to_grid_cells` is set and no cell contains the
   point, skip it. When `dedup_coincident` is set, skip a point whose
   (mm-rounded) coordinates were already emitted. When `exclude_open_space`
   is set, skip a point intersecting any upstream `open_space` polygon
   (reprojected 4326 → network CRS; STRtree-backed; applied after dedup —
   the legacy `_07` sequence). All decisions happen after the point index
   advances, so toggling any flag never shifts a retained point's
   deterministic id.
7. Emit one `sample_point` `FeatureWrite` per retained point with a
   deterministic `uuid5` id, WKB geometry, and an `attributes_json`
   recording the edge endpoints (`edge_u`/`edge_v`), the point index, and
   the two-node interpolation inputs `n1`/`n2` (the endpoint node ids) +
   `n1_distance`/`n2_distance` (the along-edge offsets, in metres);
   emit a `spatial_containment` `RelationshipWrite` (parent = grid_cell,
   child = sample_point) whenever a containing cell was found.
8. Return an atomic `CuratedWriteBatch` with the features and
   relationships together.

## 5. Validation & expectations

`SamplePointExpectations` sets `expected_min_features = 1` and
`expected_min_relationships = 1` — a real-city apply produces tens of
thousands of each, while synthetic micro-graph tests may produce only
one or two; the gate is a backstop against an empty derivation.
`expected_min_observations` keeps its `ExpectationSet` default (`0`).

## 6. Error conditions

- `ValueError` — `interval_m <= 0`; the upstream `raster_grid` loader
  produced zero features; or the `network` sentinel feature is absent
  from the upstream network loader's results.
- `FileNotFoundError` — a network graph artifact referenced by the
  sentinel's `attributes_json["nodes_path"]` / `["edges_path"]` is not on
  disk.

All `ValueError`s are re-raised uniformly by the runner as a loader
registry error.

## 7. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`M10_PLAN.md`](../../M10_PLAN.md) — slice 10.1: the sample-point foundation loader
- [`07_INDICATOR_ARCHITECTURE.md`](../../07_INDICATOR_ARCHITECTURE.md) — the indicator subsystem this loader feeds
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
