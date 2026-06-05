---
loader_class: GridLoader
module: ghsci.loaders.builtins.grid
integration_role: grid_cells
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [region]
optional_upstream_loaders: []
produces_feature_types: [grid_cell]
produces_relationship_kinds: [spatial_containment]
produces_observation_keys: []
parameters_model: GridLoaderParams
parameters_fields:
  [cell_size_deg, cell_size_m, feature_type_id, metric_crs, min_intersection_pct, region_record_ref, source_record_ref_prefix]
expectation_set: GridExpectations
expectation_fields:
  [expected_min_features, expected_min_observations, expected_min_relationships, suite_failure_threshold]
---

# GridLoader specification

## 1. Purpose

`GridLoader` is the **derived tessellation loader**: it consumes the
project's region feature and tiles it into a regular grid of `grid_cell`
features, writing each cell plus its `spatial_containment` relationship to
the parent region in one atomic `CuratedWriteBatch`. It exists for
synthetic-grid workflows — admin grids, sample-point bins, visualization
grids — that are not tied to a raster's native pixel layout. For raster
products (population, DEM, NDVI) use `RasterGridLoader` instead, whose
cells *are* the raster pixels.

## 2. Identity

- **Integration role** — `grid_cells`
- **Provider** — `derived` (no external fetch; tessellates an upstream feature)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — `region`
- **Optional upstreams** — none
- **Produces** — feature type `grid_cell`; relationship kind `spatial_containment`; no observations

## 3. Configuration parameters

`GridLoaderParams` (Pydantic v2, `extra="forbid"`, frozen).

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `cell_size_deg` | `float \| None` | `None` | degree mode | Edge length of each square cell in degrees. Modern v2 default mode. Mutually exclusive with `cell_size_m`. |
| `cell_size_m` | `float \| None` | `None` | metric mode | Edge length of each square cell in metres; requires `metric_crs`. Legacy default 100 m. Mutually exclusive with `cell_size_deg`. |
| `metric_crs` | `str \| None` | `None` | `cell_size_m` set | Metric CRS the tessellation runs in (e.g. `EPSG:5635`, `EPSG:3857`, or a local UTM zone). Cells are built here, then reprojected to EPSG:4326 for storage. Ignored in degree mode. |
| `feature_type_id` | `str` | — | always | The pre-registered `feature_type.id` for `grid_cell`, stamped on every cell row. |
| `region_record_ref` | `str` | `project_region` | — | `source_record_ref` of the upstream region feature to tessellate. v1 has one region per project so the default matches RegionLoader's stable key. |
| `source_record_ref_prefix` | `str` | `cell` | — | Prefix for synthesized cell `source_record_ref` values; `index_x`/`index_y` are appended (`cell_0_0`, `cell_0_1`, …). Stable across re-applies. |
| `min_intersection_pct` | `float \| None` | `None` | — | Drop cells whose region-intersection covers less than this fraction (0.0–1.0) of the cell's area. `None` keeps every touching cell (modern v2). Legacy v0 uses `0.1`. Every cell still records the computed fraction in `attributes_json["area_intersection_pct"]`. |

The `_exactly_one_cell_size` model validator enforces that exactly one of
`cell_size_deg` / `cell_size_m` is set, that the chosen size is `> 0`,
that `cell_size_m` is accompanied by `metric_crs`, and that
`min_intersection_pct` (when set) lies in `[0.0, 1.0]`.

## 4. Behavior

The single `derive` step:

1. Validate `ctx.params` into `GridLoaderParams` and resolve
   `feature_type_id`.
2. Pick the upstream region by a strict `source_record_ref` match
   (`_pick_region` — no single-feature fallback, which would silently
   choose the wrong region in multi-region projects) and decode its WKB
   polygon.
3. Select the walker: `_walk_grid_metric` when `cell_size_m` is set
   (reproject region into `metric_crs`, walk in metric squares, reproject
   each cell back to EPSG:4326), otherwise `_walk_grid` (walk the region's
   bbox in `cell_size_deg` increments). Each walker yields
   `(index_x, index_y, cell_polygon, area_intersection_pct)`, skipping
   cells with empty region-intersection.
4. Drop any cell whose `area_intersection_pct` is below
   `min_intersection_pct` when that filter is set.
5. For each surviving cell, derive a deterministic UUID5 feature id from
   `feature_type_id` + `source_id` + the synthesized record ref, WKB-encode
   the geometry, and emit one `grid_cell` `FeatureWrite` (with
   `index_x`, `index_y`, `area_intersection_pct` in `attributes_json`)
   plus one `spatial_containment` `RelationshipWrite` from the region
   (parent) to the cell (child).
6. Return a `CuratedWriteBatch` carrying all cells and relationships.

## 5. Validation & expectations

`GridExpectations` sets `expected_min_features = 1` and
`expected_min_relationships = 1` — a non-degenerate apply produces at
least one cell, and rejecting zero-cell runs catches a degenerate region
or a `cell_size_deg` too large for the bbox. Because containment edges
are one-per-cell, the relationship floor is redundant with the feature
floor — the cell-count check captures both. `expected_min_observations`
and `suite_failure_threshold` keep their `ExpectationSet` defaults
(`0`, `0.2`); GridLoader emits no observations.

## 6. Error conditions

All raised as `ValueError` (the runner re-raises uniformly as a loader
registry error):

- Neither or both of `cell_size_deg` / `cell_size_m` set, or a
  non-positive cell size, or `cell_size_m` without `metric_crs` — all
  from the `_exactly_one_cell_size` model validator.
- `min_intersection_pct` outside `[0.0, 1.0]`.
- The named `region_record_ref` not found in the upstream `region`
  loader's results (`_pick_region` reports the record refs it did see).

## 7. Legacy parity

Metric mode (`cell_size_m` + `metric_crs`) reproduces legacy GHSCI v0's
100 m grid built in the city's local metric CRS — per-cell *metric* area
is exactly equal across cells (the legacy invariant), even though the
EPSG:4326 reprojected geometries are slightly distorted from squares.
`min_intersection_pct=0.1` mirrors the legacy SQL filter
`ST_Area(ST_Intersection(cell, region)) / ST_Area(cell) >= 0.1` that
drops boundary-only cells from grid-level rollups. Modern v2 analyses use
degree mode and leave `min_intersection_pct` unset.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract; `CuratedWriteBatch` with relationships
- [`06_CANONICAL_DATA_MODEL.md`](../../06_CANONICAL_DATA_MODEL.md) — `feature_relationship` rules and the storage CRS invariant
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
